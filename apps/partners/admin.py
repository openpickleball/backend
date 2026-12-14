"""Admin for Partner Applications, Organizer Application Grants, and Club
Application Grants.

django-oauth-toolkit registers its own admin for the swapped Application
model. This module runs after it (``apps.partners`` follows
``oauth2_provider`` in ``INSTALLED_APPS``) and replaces it.

The client secret is shown only on the add form, as the generated value
to copy before saving; it is stored hashed and never shown again. The
purpose and security contact are read-only once given (#430), and
the open production access request is shown read-only and filtered.
Approval, the Scope Set, the Log in with OPEN approval (#75), the
direct submission approval (#554), and the rest of the review state are
read-only: ten actions change them through
the approval service (``apps.partners.approval``, #29), each with a typed
reason, shown only to an Account with
``partners.review_partnerapplication``. The trial of an application
approved for direct submission (#557) is shown, never changed: only the
daily task ends it.
"""

from collections.abc import Callable
from datetime import UTC
from typing import Any

from django import forms
from django.contrib import admin, messages
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import QuerySet
from django.http import HttpRequest
from oauth2_provider.admin import ApplicationAdmin

from apps.accounts.deletion import is_deleted_email
from apps.accounts.locks import hold_active_account
from apps.audit.access import delete_access_row
from apps.audit.admin_access import AccessAuditAdminMixin
from apps.audit.admin_actions import ReasonActionForm, action_reason, reason_problem
from apps.audit.admin_audit import audited_by_service
from apps.partners.approval import (
    DIRECT_FIRST_STALE,
    ApprovalOutcome,
    ApprovalRefused,
    NotAllowedToReview,
    approval_problem,
    approve_application,
    approve_direct,
    approve_linking,
    direct_first_counts,
    direct_problem,
    direct_state_problem,
    linking_problem,
    reject_application,
    revoke_application,
    set_scope_set,
    suspend_application,
    unsuspend_application,
    withdraw_direct,
    withdraw_linking,
)
from apps.partners.models import (
    DIRECT_FIELDS,
    LINKING_FIELDS,
    NOT_IN_FULL_SAVE,
    REVIEW_PERMISSION,
    ClubApplicationGrant,
    OrganizerApplicationGrant,
    PartnerApplication,
)
from apps.partners.scopes import ScopeSet
from apps.partners.trials import trial_progress

# Every secret is hashed (a check constraint), so the choice is never shown.
_ALWAYS_EXCLUDED: tuple[str, ...] = ("hash_client_secret",)

# Fixed texts, never a submitted value or an application's name.
BLANK_REVIEW_REASON = "Give a reason to review partner applications."
SCOPE_SET_PROBLEM = "Choose the Scope Set: read only or submitter."
MEETS_RULES = "Meets the approval rules (the sandbox check is deferred, ADR 0114)."
MEETS_LINKING_RULES = "Meets the Log in with OPEN rules."
LINKING_APPROVED = "Approved for Log in with OPEN."
# The direct submission check line (#554), each followed by the reminder.
DIRECT_APPROVED = "Approved."
# An approval whose state rules now fail (direct_state_problem: revoked,
# suspended, not production approved, no matches:write), which ends
# direct authority: followed by the failing rule.
DIRECT_NOT_IN_FORCE = "Approved, not in force:"
# An approval in force whose approval-time rules (owner, Organizer, name)
# now fail: followed by the failing rule. It keeps direct authority.
DIRECT_NOT_TODAY = "Approved. Would not be approved today:"
DIRECT_FIRST_RECORDED = "First approval recorded; a second moderator completes it."
DIRECT_READY = "Ready for a first approval."
DIRECT_NAME_REMINDER = (
    "Its name is shown publicly on its direct matches: refuse a name that is "
    "a person's name."
)
# An approved application needs a request only to widen (#430).
APPROVED_NO_REQUEST = "Approved. No production access request is open."
_GRANTED = (ScopeSet.READ_ONLY, ScopeSet.SUBMITTER)
# Read-only once reviewed (get_readonly_fields).
_REVIEWED_LINKS = ("user", "organizer")
# Read-only once an application has a Log in with OPEN approval or a
# pending first one (#75): the linking review vetted where codes go and
# that the client keeps a secret.
_LINKING_REVIEWED = ("redirect_uris", "client_type")
# Registration data, read-only once given (#430, the owner's decision 3);
# staff may fill an empty one on an application made before #430 while
# its owner is active, never after Account deletion cleared it. The requested Scope Set stays editable (see
# get_readonly_fields).
_REGISTRATION_DATA = ("purpose", "security_contact_email")

admin.site.unregister(PartnerApplication)


class PartnerApplicationActionForm(ReasonActionForm):
    """The reason, plus the Scope Set for approve and set Scope Set.

    Not required or checked here (an invalid action form makes Django say
    only "No action selected."): those two actions check it.
    """

    # A select, but a plain text field, so a posted value outside the
    # choices reaches the action's own check (and its warning).
    scope_set = forms.CharField(
        required=False,
        label="Scope Set:",
        widget=forms.Select(
            choices=[
                ("", "---------"),
                *[(value, label) for value, label in ScopeSet.choices if value],
            ]
        ),
    )


def _owner_deleted(application: PartnerApplication) -> bool:
    """Whether the owner Account is inactive or holds a deletion's
    placeholder address (ADR 0048). An application with no owner is
    not: deletion keeps the owner row."""
    owner = application.user
    return owner is not None and (not owner.is_active or is_deleted_email(owner.email))


def _hold_undeleted_account(account_id: int) -> bool:
    """Hold the Account row ``FOR KEY SHARE`` and return whether it still
    exists and was not cleared by a deletion.

    It waits for a deletion in flight, and a later one waits for the
    caller's commit. An Account that staff only deactivated is not deleted.
    """
    if hold_active_account(account_id):
        return True
    email = (
        get_user_model()
        ._default_manager.filter(pk=account_id)
        .values_list("email", flat=True)
        .first()
    )
    return email is not None and not is_deleted_email(email)


def _scope_set(request: HttpRequest) -> str | None:
    """The posted Scope Set, or None when blank or not one of the two."""
    raw = request.POST.get("scope_set", "")
    return raw if isinstance(raw, str) and raw in _GRANTED else None


@admin.register(PartnerApplication)
class PartnerApplicationAdmin(AccessAuditAdminMixin, ApplicationAdmin):
    list_display = (
        "pk",
        "client_id",
        "name",
        "organizer",
        "client_type",
        "authorization_grant_type",
        "is_sandbox",
        "approved_at",
        "scope_set",
        "suspended_at",
        "revoked_at",
        "production_requested_at",
    )
    list_filter = (
        "is_sandbox",
        "production_requested_at",
        "requested_scope_set",
        "scope_set",
        "client_type",
        "authorization_grant_type",
        "registration_source",
    )
    list_select_related = ("organizer",)
    raw_id_fields = ("user", "organizer")
    # No public page (PartnerApplication.get_absolute_url).
    view_on_site = False
    readonly_fields = (
        "registration_source",
        "cimd_expires_at",
        "is_sandbox",
        "sharing_rules_accepted_at",
        "approval_check",
        "approved_at",
        "approved_by",
        "scope_set",
        "first_approved_at",
        "first_approved_by",
        "first_approved_scope_set",
        "suspended_at",
        "revoked_at",
        "production_requested_at",
        "linking_check",
        *LINKING_FIELDS,
        "direct_check",
        "direct_trial",
        *DIRECT_FIELDS,
    )
    actions = (
        "approve_selected",
        "reject_selected",
        "suspend_selected",
        "unsuspend_selected",
        "revoke_selected",
        "set_scope_set_selected",
        "approve_linking_selected",
        "withdraw_linking_selected",
        "approve_direct_selected",
        "withdraw_direct_selected",
    )
    action_form = PartnerApplicationActionForm

    def get_exclude(
        self, request: HttpRequest, obj: PartnerApplication | None = None
    ) -> tuple[str, ...]:
        if obj is None:
            return _ALWAYS_EXCLUDED
        # A saved secret is a hash: never shown, and not replaced here.
        return (*_ALWAYS_EXCLUDED, "client_secret")

    def get_readonly_fields(
        self, request: HttpRequest, obj: PartnerApplication | None = None
    ) -> tuple[str, ...]:
        """The registration data once given on an existing application
        (#430; an empty one stays editable for staff while the owner is
        active with a real address), and the
        owner and Organizer too, once a review relied on them: approved, a
        pending first approval, or revoked.

        Otherwise staff could give a platform an Organizer, approve it
        alone, and clear the Organizer again. The requested Scope Set stays
        editable, so staff can fill it on an application approved before
        #28 or widen a request: approval and set Scope Set check it again
        under the row lock, and approval needs an open production access
        request, so an edit grants nothing by itself.

        The redirect URIs and client type too, once the application has a
        Log in with OPEN approval or a pending first one (#75).

        The name too, once the application has a direct submission
        approval or a pending first one (#554): it is shown publicly on
        its direct matches, so the name the moderators approved cannot
        change under them. An empty name too, while the owner Account
        is deleted or deactivated (#615): deletion clears the name of an
        application that was never approved, and a change page opened
        before it still posts the old one. A name that is still stored
        stays editable: deletion keeps the name of an application that was
        ever approved, players may see it, and staff must be able to
        correct it once its direct approval is withdrawn.

        ``save_model`` reads these again on the stored row, so a field
        listed here is also safe from a save that overlaps the change that
        made it read-only.
        """
        fields = tuple(super().get_readonly_fields(request, obj))
        owner_gone = obj is not None and _owner_deleted(obj)
        if obj is not None:
            # Only once given: staff may fill an empty one on an
            # application made before #430, but never on a deleted (or
            # deactivated) owner's, whose data deletion cleared.
            fields = (
                *fields,
                *(
                    name
                    for name in _REGISTRATION_DATA
                    if owner_gone or getattr(obj, name)
                ),
            )
        if obj is not None and (
            obj.linking_approved_at is not None
            or obj.linking_first_approved_at is not None
        ):
            # The Log in with OPEN review relied on them (#75).
            fields = (*fields, *_LINKING_REVIEWED)
        if obj is not None and (
            (owner_gone and not obj.name)
            or obj.direct_approved_at is not None
            or obj.direct_first_approved_at is not None
        ):
            # The direct submission review approved this name (#554), or
            # the owner is gone and it is empty, as deletion leaves one it
            # clears (#615).
            fields = (*fields, "name")
        if obj is not None and (
            obj.approved_at is not None
            or obj.first_approved_at is not None
            or obj.revoked_at is not None
        ):
            return (*fields, *_REVIEWED_LINKS)
        return fields

    def _refuse_stale_save(self, request: HttpRequest, obj: PartnerApplication) -> None:
        """Lock the stored row and refuse a save that would change a field
        that is read-only on it now, or name a deleted owner (#615).

        The view chose its read-only fields from the row it loaded, and a
        full save writes every loaded field. So a review, an Account
        deletion, or another save that committed since could be
        overwritten, by an edit or by the old value the form still holds.
        Refused with 403, writing nothing:

        - the application no longer exists;
        - a field that ``get_readonly_fields`` names for the stored row,
          and that a full save writes, would get another value. That is
          the fields a review relied on, the registration data once given
          or once the owner is gone, an empty name once the owner is gone,
          and the always read-only ones a full save writes (``registration_source``,
          ``cimd_expires_at``, and ``sharing_rules_accepted_at``);
        - the save would change the owner to an Account that is deleted
          now: the data its deletion cleared could come back with it.

        Never saved in part: the Audit Event and the success message would
        name a change that was not made. A read-only field with the same
        value refuses nothing, and a stale value of a field that is still
        editable is saved as before.
        """
        # FOR NO KEY UPDATE: it waits for the FOR UPDATE that a review and
        # Account deletion take. The save's own UPDATE locks this row
        # anyway (FOR UPDATE when the unique client_id changes), so taking
        # it first adds no lock order. The stored owner is read after it,
        # in its own query (never select_related: a join would return the
        # owner as it was before the wait).
        stored = (
            PartnerApplication.objects.select_for_update(no_key=True, of=("self",))
            .filter(pk=obj.pk)
            .first()
        )
        if stored is None:
            raise PermissionDenied
        readonly = set(self.get_readonly_fields(request, stored))
        for field in PartnerApplication._meta.concrete_fields:
            if (
                field.name in readonly
                and field.name not in NOT_IN_FULL_SAVE
                and field.value_from_object(obj) != field.value_from_object(stored)
            ):
                raise PermissionDenied
        # The same lock the new owner's foreign key check takes at commit,
        # after the application's, as there.
        if (
            obj.user_id is not None
            and obj.user_id != stored.user_id
            and not _hold_undeleted_account(obj.user_id)
        ):
            raise PermissionDenied

    def save_model(
        self,
        request: HttpRequest,
        obj: PartnerApplication,
        form: forms.ModelForm[PartnerApplication],
        change: bool,
    ) -> None:
        """Save a change only when the stored row still allows it
        (``_refuse_stale_save``). Django's change view runs this
        in its transaction, so the lock lasts until the change commits."""
        if change:
            self._refuse_stale_save(request, obj)
        super().save_model(request, obj, form, change)

    def has_review_permission(self, request: HttpRequest) -> bool:
        """Django shows an action marked ``permissions=["review"]`` only
        when this is True. The service checks the actor again."""
        return request.user.has_perm(REVIEW_PERMISSION)

    @admin.display(description="Approval check")
    def approval_check(self, application: PartnerApplication) -> str:
        """The approval rules for the requested Scope Set, as fixed text."""
        if application.pk is None:
            return "-"
        if application.is_approved and application.production_requested_at is None:
            return APPROVED_NO_REQUEST
        problem = approval_problem(application, application.requested_scope_set)
        return MEETS_RULES if problem is None else problem

    @admin.display(description="Linking check")
    def linking_check(self, application: PartnerApplication) -> str:
        """The Log in with OPEN rules (#75), as fixed text."""
        if application.pk is None:
            return "-"
        if application.linking_approved_at is not None:
            return LINKING_APPROVED
        problem = linking_problem(application)
        return MEETS_LINKING_RULES if problem is None else problem

    @admin.display(description="Direct submission check")
    def direct_check(self, application: PartnerApplication) -> str:
        """The direct submission state or rules (#554), as fixed text,
        always followed by the reminder about the public name.

        An approval whose state rules fail (``direct_state_problem``:
        revoked, suspended, unapproved, no ``matches:write``) is not in
        force: ``DIRECT_NOT_IN_FORCE`` and the rule. One whose
        approval-time rules fail (owner, Organizer, name) stays in force,
        as the owner decided: ``DIRECT_NOT_TODAY`` and the rule. A pending
        first approval shows the failing
        rule, or ``DIRECT_FIRST_STALE`` when its moderator no longer
        counts (``direct_first_counts``), since a second approval would be
        refused."""
        if application.pk is None:
            return "-"
        problem = direct_problem(application)
        if application.direct_approved_at is not None:
            ended = direct_state_problem(application)
            if ended is not None:
                state = f"{DIRECT_NOT_IN_FORCE} {ended}"
            elif problem is not None:
                state = f"{DIRECT_NOT_TODAY} {problem}"
            else:
                state = DIRECT_APPROVED
        elif application.direct_first_approved_at is not None:
            if problem is not None:
                state = problem
            elif not direct_first_counts(application):
                state = DIRECT_FIRST_STALE
            else:
                state = DIRECT_FIRST_RECORDED
        else:
            state = problem or DIRECT_READY
        return f"{state} {DIRECT_NAME_REMINDER}"

    @admin.display(description="Direct submission trial")
    def direct_trial(self, application: PartnerApplication) -> str:
        """The trial's state and progress (#557, ADR 0128): counts and
        dates only. A suspended application keeps its trial state."""
        if application.direct_trial_ended_at is not None:
            ended = application.direct_trial_ended_at.astimezone(UTC).date()
            return f"Ended {ended.isoformat()} (UTC)"
        progress = trial_progress(application)
        if progress.earliest_end is None:
            return "-"
        return (
            f"In trial: {progress.confirmed_matches} of "
            f"{progress.matches_required} trial matches confirmed; earliest end "
            f"{progress.earliest_end.astimezone(UTC).date().isoformat()} (UTC)"
        )

    @audited_by_service
    @admin.action(
        permissions=["review"],
        description="Approve selected (first approval for a platform)",
    )
    def approve_selected(
        self, request: HttpRequest, queryset: QuerySet[PartnerApplication]
    ) -> None:
        scope_set = _scope_set(request)
        if scope_set is None:
            self.message_user(request, SCOPE_SET_PROBLEM, level=messages.WARNING)
            return
        outcomes = self._apply(
            request,
            queryset,
            lambda app, actor, reason: approve_application(
                app, actor=actor, scope_set=scope_set, reason=reason
            ),
        )
        approved = outcomes.count(ApprovalOutcome.APPROVED)
        first = outcomes.count(ApprovalOutcome.FIRST_RECORDED)
        if first:
            self.message_user(
                request,
                f"{first} first approval(s) recorded. A second moderator must approve.",
            )
        if approved:
            self.message_user(request, f"{approved} application(s) approved.")

    @audited_by_service
    @admin.action(permissions=["review"], description="Reject selected")
    def reject_selected(
        self, request: HttpRequest, queryset: QuerySet[PartnerApplication]
    ) -> None:
        self._apply_and_count(request, queryset, reject_application, "rejected")

    @audited_by_service
    @admin.action(
        permissions=["review"], description="Suspend selected (ends their tokens)"
    )
    def suspend_selected(
        self, request: HttpRequest, queryset: QuerySet[PartnerApplication]
    ) -> None:
        self._apply_and_count(request, queryset, suspend_application, "suspended")

    @audited_by_service
    @admin.action(permissions=["review"], description="Unsuspend selected")
    def unsuspend_selected(
        self, request: HttpRequest, queryset: QuerySet[PartnerApplication]
    ) -> None:
        self._apply_and_count(request, queryset, unsuspend_application, "unsuspended")

    @audited_by_service
    @admin.action(
        permissions=["review"],
        description="Revoke selected for good (ends their tokens)",
    )
    def revoke_selected(
        self, request: HttpRequest, queryset: QuerySet[PartnerApplication]
    ) -> None:
        self._apply_and_count(request, queryset, revoke_application, "revoked")

    @audited_by_service
    @admin.action(permissions=["review"], description="Set Scope Set of selected")
    def set_scope_set_selected(
        self, request: HttpRequest, queryset: QuerySet[PartnerApplication]
    ) -> None:
        scope_set = _scope_set(request)
        if scope_set is None:
            self.message_user(request, SCOPE_SET_PROBLEM, level=messages.WARNING)
            return
        changed = self._apply(
            request,
            queryset,
            lambda app, actor, reason: set_scope_set(
                app, actor=actor, scope_set=scope_set, reason=reason
            ),
        )
        count = changed.count(True)
        if count:
            self.message_user(request, f"Scope Set changed on {count} application(s).")

    @audited_by_service
    @admin.action(
        permissions=["review"],
        description="Approve Log in with OPEN (first approval for a platform)",
    )
    def approve_linking_selected(
        self, request: HttpRequest, queryset: QuerySet[PartnerApplication]
    ) -> None:
        outcomes = self._apply(
            request,
            queryset,
            lambda app, actor, reason: approve_linking(app, actor=actor, reason=reason),
        )
        approved = outcomes.count(ApprovalOutcome.APPROVED)
        first = outcomes.count(ApprovalOutcome.FIRST_RECORDED)
        if first:
            self.message_user(
                request,
                f"{first} first Log in with OPEN approval(s) recorded. A second "
                "moderator must approve.",
            )
        if approved:
            self.message_user(
                request, f"{approved} application(s) approved for Log in with OPEN."
            )

    @audited_by_service
    @admin.action(
        permissions=["review"],
        description="Withdraw Log in with OPEN (ends their player tokens)",
    )
    def withdraw_linking_selected(
        self, request: HttpRequest, queryset: QuerySet[PartnerApplication]
    ) -> None:
        self._apply_and_count(
            request, queryset, withdraw_linking, "withdrawn from Log in with OPEN"
        )

    @audited_by_service
    @admin.action(
        permissions=["review"],
        description="Approve for direct submission",
    )
    def approve_direct_selected(
        self, request: HttpRequest, queryset: QuerySet[PartnerApplication]
    ) -> None:
        outcomes = self._apply(
            request,
            queryset,
            lambda app, actor, reason: approve_direct(app, actor=actor, reason=reason),
        )
        approved = outcomes.count(ApprovalOutcome.APPROVED)
        first = outcomes.count(ApprovalOutcome.FIRST_RECORDED)
        if first:
            self.message_user(
                request,
                f"{first} first direct submission approval(s) recorded. A "
                "second moderator must approve.",
            )
        if approved:
            self.message_user(
                request, f"{approved} application(s) approved for direct submission."
            )

    @audited_by_service
    @admin.action(permissions=["review"], description="Withdraw direct submission")
    def withdraw_direct_selected(
        self, request: HttpRequest, queryset: QuerySet[PartnerApplication]
    ) -> None:
        self._apply_and_count(
            request, queryset, withdraw_direct, "withdrawn from direct submission"
        )

    def _apply_and_count(
        self,
        request: HttpRequest,
        queryset: QuerySet[PartnerApplication],
        change: Callable[..., bool],
        done: str,
    ) -> None:
        results = self._apply(
            request,
            queryset,
            lambda app, actor, reason: change(app, actor=actor, reason=reason),
        )
        count = results.count(True)
        if count:
            self.message_user(request, f"{count} application(s) {done}.")

    def _apply(
        self,
        request: HttpRequest,
        queryset: QuerySet[PartnerApplication],
        change: Callable[[PartnerApplication, Any, str], Any],
    ) -> list[Any]:
        """Run ``change`` on each selected application, in pk order, and
        return its results. Each refusal is a warning by client id with
        fixed text; the rest of the selection goes through."""
        reason = action_reason(request)
        problem = reason_problem(reason, BLANK_REVIEW_REASON)
        if problem is not None:
            self.message_user(request, problem, level=messages.WARNING)
            return []
        results: list[Any] = []
        for application in queryset.order_by("pk"):
            try:
                results.append(change(application, request.user, reason))
            except (NotAllowedToReview, ApprovalRefused) as refused:
                # The service's fixed text, never an input.
                self._warn(request, application, str(refused))
            except PartnerApplication.DoesNotExist:
                # Deleted after the action loaded it.
                self._warn(request, application, "it no longer exists.")
        return results

    def _warn(
        self, request: HttpRequest, application: PartnerApplication, why: str
    ) -> None:
        # The client id only: the name may name a person.
        self.message_user(
            request,
            f"{application.client_id} was not changed: {why}",
            level=messages.WARNING,
        )


@admin.register(OrganizerApplicationGrant)
class OrganizerApplicationGrantAdmin(
    AccessAuditAdminMixin, admin.ModelAdmin[OrganizerApplicationGrant]
):
    # apps.audit.access records the Audit Events (#101).
    audited_by_service = True
    list_display = ("organizer", "application", "created_at")
    list_select_related = ("organizer", "application")
    raw_id_fields = ("organizer", "application")
    readonly_fields = ("created_at",)


@admin.register(ClubApplicationGrant)
class ClubApplicationGrantAdmin(
    AccessAuditAdminMixin, admin.ModelAdmin[ClubApplicationGrant]
):
    """Each delete goes through ``delete_access_row``, which also tells the
    Club's admins; the mixin's deletes only record the Audit Event."""

    # apps.audit.access records the Audit Events (#101).
    audited_by_service = True
    list_display = ("club", "application", "created_at")
    list_select_related = ("club", "application")
    raw_id_fields = ("club", "application")
    readonly_fields = ("created_at",)

    def delete_model(self, request: HttpRequest, obj: ClubApplicationGrant) -> None:
        delete_access_row(obj, actor=request.user)

    def delete_queryset(
        self, request: HttpRequest, queryset: QuerySet[ClubApplicationGrant]
    ) -> None:
        with transaction.atomic():
            for grant in queryset.order_by("pk"):
                delete_access_row(grant, actor=request.user)
