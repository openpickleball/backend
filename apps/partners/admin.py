"""Admin for Partner Applications, app reviews, Organizer Application
Grants, and Club Application Grants.

django-oauth-toolkit registers its own admin for the swapped Application
model. This module runs after it (``apps.partners`` follows
``oauth2_provider`` in ``INSTALLED_APPS``) and replaces it.

It replaces the toolkit's admins of access tokens, refresh tokens, grants,
and ID tokens too: each is for reading, and only a superuser revokes a
token there (#978).

The client secret is shown only on the add form, as the generated value
to copy before saving; it is stored hashed and never shown again. The
purpose and security contact are read-only once given (#430), and
the open production access request is shown read-only and filtered.
Approval, the Scope Set, the Log in with OPEN approval (#75), the
direct submission approval (#554), and the rest of the review state are
read-only, and so is whether it is an AI assistant (#942): thirteen actions
change them through
the approval service (``apps.partners.approval``, #29), each with a typed
reason, shown only to an Account with
``partners.review_partnerapplication``. The trial of an application
approved for direct submission (#557) is shown, never changed: only the
daily task ends it.

The four approving actions (approve, unsuspend, approve Log in with OPEN,
and approve for direct submission) approve only what the moderator saw
(#631). The list shows each application's review version
(``apps.partners.approval.review_version``) as a short code, with the full
value in a hidden input inside the changelist form, so the action posts
it; the change page shows the same short code. A GET of an existing
application's change page also keeps the version of the row that page
was rendered from in the session, for the 100 change pages opened most
recently, and an approving action refuses a row whose posted version
differs from it with ``CHANGED_SINCE_REVIEW``: the change page shows
fields the list does not. After the row changes, the moderator's own
save from the change page included, the approval is refused until the
moderator opens that application's change page again. A moderator who
never opened that page, or whose entry was pushed out or lost to two
tabs writing the session at once, is held to the list's version only. The service refuses a row whose version changed
since, and a row posted without one (such as one selected with "select
all" across pages) is refused here. Both warn by ``client_id`` with fixed
text; the rest of the selection goes through. The other nine actions take
no version.

An AI assistant (#942, ADR 0159) is approved with the Scope Set left
blank: approve then goes through for the assistants in the selection and
warns for each other row. Its client type and requested Scope Set are
read-only. One action reads an assistant's client ID metadata document
(#943), from the address typed beside the reason or the one it has, for one
selected application at a time. The client id and return addresses of an
assistant that has one are read-only, and no form takes a client id that
starts with ``https://``.

App reviews (#560) are read-only here too. A moderator clears open ones
with a typed reason
(``apps.partners.approval.clear_application_review``). A review's page
links the application's direct matches in the match admin, and the
application's page and list link its open review. An Account never sees a review of an
application it owns or whose owning Organizer it is a member of: the
review admin leaves it out, and the application's page and list say only
that it is not shown.
"""

from collections.abc import Callable
from datetime import UTC
from functools import partial
from typing import Any

from django import forms
from django.contrib import admin, messages
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.db.models import (
    BooleanField,
    Case,
    OuterRef,
    Q,
    QuerySet,
    Subquery,
    Value,
    When,
)
from django.http import HttpRequest, HttpResponse
from django.urls import reverse
from django.utils.html import format_html
from django.utils.http import urlencode
from django.utils.safestring import SafeString
from oauth2_provider.admin import (
    AccessTokenAdmin,
    ApplicationAdmin,
    GrantAdmin,
    IDTokenAdmin,
    RefreshTokenAdmin,
)
from oauth2_provider.forms import ApplicationForm
from oauth2_provider.models import (
    get_access_token_model,
    get_grant_model,
    get_id_token_model,
    get_refresh_token_model,
)

from apps.accounts.deletion import is_deleted_email
from apps.accounts.locks import hold_active_account
from apps.audit.admin_access import AccessAuditAdminMixin
from apps.audit.admin_actions import ReasonActionForm, action_reason, reason_problem
from apps.audit.admin_audit import audited_by_service
from apps.clubs.models import OrganizerMember, hold_open_organizer
from apps.partners.approval import (
    CHANGED_SINCE_REVIEW,
    DIRECT_FIRST_STALE,
    ApprovalOutcome,
    ApprovalRefused,
    NotAllowedToReview,
    approval_problem,
    approve_application,
    approve_direct,
    approve_linking,
    clear_application_review,
    direct_first_counts,
    direct_problem,
    direct_state_problem,
    linking_problem,
    read_client_document,
    reject_application,
    review_version,
    revoke_application,
    set_assistant,
    set_scope_set,
    suspend_application,
    unsuspend_application,
    withdraw_direct,
    withdraw_linking,
)
from apps.partners.client_documents import is_document_address
from apps.partners.models import (
    ASSISTANT_FIELDS,
    DIRECT_FIELDS,
    LINKING_FIELDS,
    NOT_IN_FULL_SAVE,
    REVIEW_PERMISSION,
    ApplicationReview,
    ClubApplicationGrant,
    OrganizerApplicationGrant,
    PartnerApplication,
)
from apps.partners.scopes import GRANTED_SCOPE_SETS, ScopeSet
from apps.partners.trials import trial_progress

# Every secret is hashed (a check constraint), so the choice is never shown.
_ALWAYS_EXCLUDED: tuple[str, ...] = ("hash_client_secret",)

# Fixed texts, never a submitted value or an application's name.
BLANK_REVIEW_REASON = "Give a reason to review partner applications."
BLANK_CLEAR_REASON = "Give a reason to clear app reviews."
NO_OPEN_REVIEW = "None"
# For a viewer tied to the application, or who may not view app reviews:
# the same text whether or not one is open.
REVIEW_NOT_SHOWN = "Not shown to you"
VIEW_APP_REVIEW_PERMISSION = "partners.view_applicationreview"
VIEW_MATCH_PERMISSION = "matches.view_match"
SCOPE_SET_PROBLEM = "Choose the Scope Set: read only, results only, or submitter."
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
# An approving action's row posted without its review version (#631).
NO_REVIEW_VERSION = (
    "Its review version was not posted. Run the action from the list, "
    "where the review version is shown."
)
# The posted field for an application's review version, by pk.
_REVIEW_VERSION_FIELD = "review_version_{}"
# How much of the version the list and the change page show.
_SHORT_VERSION = 8
# The session key of the versions the change pages a moderator opened
# showed, by pk (#631), and how many of the most recently opened it
# keeps. An attribute that carries the version a GET of the change page
# was rendered from to its short code.
_SEEN_VERSIONS_KEY = "partners_review_versions"
_SEEN_VERSIONS_KEPT = 100
_SHOWN_VERSION_ATTRIBUTE = "_open_review_version_shown"
# Read-only while a platform's first production approval is pending
# (#631): the second moderator approves what the first saw.
_FIRST_APPROVAL_REVIEWED = ("name", "redirect_uris", "client_type")
# An approved application needs a request only to widen (#430).
APPROVED_NO_REQUEST = "Approved. No production access request is open."
# Read-only once reviewed (get_readonly_fields).
_REVIEWED_LINKS = ("user", "organizer")
# Read-only once an application has a Log in with OPEN approval or a
# pending first one (#75): the linking review vetted where codes go and
# that the client keeps a secret.
_LINKING_REVIEWED = ("redirect_uris", "client_type")
# Read-only on an AI assistant (#942): the approval service set them with
# the mark, and a check constraint holds them.
_ASSISTANT_SHAPE = ("client_type", "requested_scope_set")
# Read-only on an AI assistant with a client ID metadata document (#943):
# both come from it.
_FROM_DOCUMENT = ("client_id", "redirect_uris")
# Registration data, read-only once given (#430, the owner's decision 3);
# staff may fill an empty one on an application made before #430 while
# its owner is active, never after Account deletion cleared it. The requested Scope Set stays editable (see
# get_readonly_fields).
_REGISTRATION_DATA = ("purpose", "security_contact_email")

for _model in (
    PartnerApplication,
    get_access_token_model(),
    get_refresh_token_model(),
    get_grant_model(),
    get_id_token_model(),
):
    admin.site.unregister(_model)


class PartnerApplicationActionForm(ReasonActionForm):
    """The reason, plus the Scope Set for approve and set Scope Set, and the
    address for reading a client ID metadata document (#943).

    Not required or checked here (an invalid action form makes Django say
    only "No action selected."): those actions check them.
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
    client_document = forms.CharField(required=False, label="Client document address:")


# The form's refusal of a web address as a client id (#943), and the texts
# of the action that reads a document.
DOCUMENT_CLIENT_ID_MESSAGE = (
    "Use the action that reads a client ID metadata document to give an "
    "application a web address as its client id."
)
DOCUMENT_ONE_APPLICATION = (
    "Select exactly one application to read its client ID metadata document."
)
DOCUMENT_UNCHANGED = "The document says what OPEN has. Nothing was changed."
# The add form's refusal of an owner a deletion cleared (#633).
DELETED_OWNER_MESSAGE = "This Account was deleted. Choose another owner."


class PartnerApplicationForm(ApplicationForm):
    """django-oauth-toolkit's admin form (the client secret help and the
    HS256 warning), refusing on the add form an owner Account that a
    deletion cleared (#633): its new application would hold registration
    data that no deletion clears. An Account that staff only deactivated
    is accepted, as on the change form, where ``_refuse_stale_save``
    checks a new owner. Refuses a typed client id that is a web address too
    (#943): only reading the document there may give one."""

    def clean_client_id(self) -> Any:
        client_id = self.cleaned_data.get("client_id")
        typed = self.instance.pk is None or client_id != self.instance.client_id
        if (
            typed
            and isinstance(client_id, str)
            and is_document_address(client_id.lower())
        ):
            raise forms.ValidationError(DOCUMENT_CLIENT_ID_MESSAGE, code="address")
        return client_id

    def clean_user(self) -> Any:
        owner = self.cleaned_data.get("user")
        if (
            self.instance.pk is None
            and owner is not None
            and not owner.is_active
            and is_deleted_email(owner.email)
        ):
            raise forms.ValidationError(DELETED_OWNER_MESSAGE, code="deleted")
        return owner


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


def _hold_organizer(organizer_id: int) -> bool:
    """Hold the Organizer row ``FOR KEY SHARE`` and return whether it
    still exists (#633) and is open (#889): one with no application can be
    deleted or closed after the form checked it.

    Taken after the owner Account and before the application row, it
    waits for the ``FOR UPDATE`` that Account deletion, member changes,
    verify, unverify, and a close take on the Organizer, so a save never
    holds the application while it waits for the Organizer.
    """
    return hold_open_organizer(organizer_id)


def _scope_set(request: HttpRequest) -> str | None:
    """The posted Scope Set, or None when blank or not one of
    ``GRANTED_SCOPE_SETS``."""
    raw = request.POST.get("scope_set", "")
    return raw if isinstance(raw, str) and raw in GRANTED_SCOPE_SETS else None


def _reviewed(request: HttpRequest, application: PartnerApplication) -> str:
    """The review version posted for ``application`` from the list (#631).

    Raises ``ApprovalRefused`` (``NO_REVIEW_VERSION``) when none was
    posted, so ``_apply`` warns by ``client_id`` and goes on with the rest:
    a row selected across pages, or a hand-made post, was never seen."""
    raw = request.POST.get(_REVIEW_VERSION_FIELD.format(application.pk))
    if not isinstance(raw, str) or not raw:
        raise ApprovalRefused(NO_REVIEW_VERSION)
    # A moderator who opened the application's change page reviewed the
    # fields the list does not show (redirect URIs, owner, purpose,
    # contact, requested Scope Set): that page's version binds them too.
    seen = request.session.get(_SEEN_VERSIONS_KEY)
    shown = seen.get(str(application.pk)) if isinstance(seen, dict) else None
    if isinstance(shown, str) and shown != raw:
        raise ApprovalRefused(CHANGED_SINCE_REVIEW)
    return raw


def _remember_version(request: HttpRequest, pk: Any, version: str) -> None:
    """Keep in the session ``version``, the review version the change page
    of application ``pk`` shows (#631), for the
    ``_SEEN_VERSIONS_KEPT`` change pages opened most recently: the one
    opened longest ago is dropped first."""
    seen = request.session.get(_SEEN_VERSIONS_KEY)
    versions: dict[str, str] = dict(seen) if isinstance(seen, dict) else {}
    versions.pop(str(pk), None)
    versions[str(pk)] = version
    while len(versions) > _SEEN_VERSIONS_KEPT:
        versions.pop(next(iter(versions)))
    request.session[_SEEN_VERSIONS_KEY] = versions


def _tied_q(request: HttpRequest, prefix: str = "") -> Q:
    """The applications the signed-in Account owns, or whose owning
    Organizer it is a member of, in any role: the ones it may not review
    (``apps.partners.approval``). ``prefix`` is the lookup path to the
    application."""
    account_id = request.user.pk
    return Q(**{f"{prefix}user_id": account_id}) | Q(
        **{
            f"{prefix}organizer_id__in": OrganizerMember.objects.filter(
                account_id=account_id
            ).values("organizer_id")
        }
    )


class OpenAppReviewFilter(admin.SimpleListFilter):
    """Applications with or without an open app review (#560). Neither
    side lists one whose review is not shown to the viewer."""

    title = "open app review"
    parameter_name = "app_review"

    def lookups(self, request: HttpRequest, model_admin: Any) -> list[tuple[str, str]]:
        return [("yes", "Open"), ("no", "None")]

    def queryset(
        self, request: HttpRequest, queryset: QuerySet[PartnerApplication]
    ) -> QuerySet[PartnerApplication]:
        if self.value() not in ("yes", "no"):
            return queryset
        # The annotations of PartnerApplicationAdmin.get_queryset, which
        # mypy does not know.
        shown: dict[str, Any] = {
            "app_review_hidden": False,
            "app_review_id__isnull": self.value() == "no",
        }
        return queryset.filter(**shown)


@admin.register(PartnerApplication)
class PartnerApplicationAdmin(AccessAuditAdminMixin, ApplicationAdmin):
    list_display = (
        "pk",
        "client_id",
        "name",
        "organizer",
        "is_assistant",
        "client_type",
        "authorization_grant_type",
        "is_sandbox",
        "approved_at",
        "scope_set",
        "suspended_at",
        "revoked_at",
        "production_requested_at",
        "open_app_review",
        "review_version_column",
    )
    list_filter = (
        OpenAppReviewFilter,
        "is_sandbox",
        "production_requested_at",
        "requested_scope_set",
        "scope_set",
        *ASSISTANT_FIELDS,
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
        *ASSISTANT_FIELDS,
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
        "card_origins",
        "linking_check",
        *LINKING_FIELDS,
        "direct_check",
        "direct_trial",
        "open_app_review",
        *DIRECT_FIELDS,
        "review_version_display",
    )
    actions = (
        "approve_selected",
        "reject_selected",
        "suspend_selected",
        "unsuspend_selected",
        "revoke_selected",
        "set_scope_set_selected",
        "mark_assistant_selected",
        "unmark_assistant_selected",
        "read_client_document_selected",
        "approve_linking_selected",
        "withdraw_linking_selected",
        "approve_direct_selected",
        "withdraw_direct_selected",
    )
    action_form = PartnerApplicationActionForm
    form = PartnerApplicationForm

    def get_queryset(self, request: HttpRequest) -> QuerySet[PartnerApplication]:
        """Each application with its open app review (#560) and whether that
        is hidden from the viewer, so ``open_app_review`` needs no query
        per row."""
        open_review = ApplicationReview.objects.filter(
            application_id=OuterRef("pk"), closed_at__isnull=True
        )
        # A condition on an empty owner or Organizer is unknown, so never
        # true: Case makes it False.
        hidden = (
            Case(
                When(_tied_q(request), then=Value(True)),
                default=Value(False),
                output_field=BooleanField(),
            )
            if request.user.has_perm(VIEW_APP_REVIEW_PERMISSION)
            else Value(True, output_field=BooleanField())
        )
        applications: QuerySet[PartnerApplication] = (
            super()
            .get_queryset(request)
            .annotate(
                app_review_hidden=hidden,
                app_review_id=Subquery(open_review.values("pk")[:1]),
                app_review_opened_at=Subquery(open_review.values("opened_at")[:1]),
                app_review_flag_count=Subquery(open_review.values("flag_count")[:1]),
            )
        )
        return applications

    def lookup_allowed(self, lookup: str, value: str, request: HttpRequest) -> bool:
        """Refuse every lookup on the app reviews and on the annotations of
        ``get_queryset`` (Django answers 400), except the list's own
        filter: the viewer may not know whether a hidden one exists
        (#560)."""
        if (
            lookup.startswith("app_review")
            and lookup != OpenAppReviewFilter.parameter_name
        ):
            return False
        return super().lookup_allowed(lookup, value, request)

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

        The name, redirect URIs, and client type too, while a platform's
        first production approval is pending (#631), so the second
        moderator completes the approval of what the first saw.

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

        The client type and the requested Scope Set of an AI assistant
        (#942): it is a public client with no Scope Set. Its client id and
        redirect URIs too, when they come from a client ID metadata document
        (#943).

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
        if obj is not None and obj.is_assistant:
            fields = (*fields, *_ASSISTANT_SHAPE)
            if is_document_address(obj.client_id):
                fields = (*fields, *_FROM_DOCUMENT)
        if obj is not None and obj.first_approved_at is not None:
            # A platform's pending first approval approved these (#631):
            # the second moderator completes what the first saw.
            fields = (*fields, *_FIRST_APPROVAL_REVIEWED)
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
            fields = (*fields, *_REVIEWED_LINKS)
        # Each once: two rules may name the same field.
        return tuple(dict.fromkeys(fields))

    def _refuse_stale_save(self, request: HttpRequest, obj: PartnerApplication) -> None:
        """Lock the stored row and refuse a save that would change a field
        that is read-only on it now, or name a deleted owner (#615).

        The view chose its read-only fields from the row it loaded, and a
        full save writes every loaded field. So a review, an Account
        deletion, or another save that committed since could be
        overwritten, by an edit or by the old value the form still holds.
        Refused with 403, writing nothing:

        - the application no longer exists, or the Organizer it names was
          deleted or closed (#889);
        - a field that ``get_readonly_fields`` names for the stored row,
          and that a full save writes, would get another value. That is
          the fields a review relied on, the registration data once given
          or once the owner is gone, an empty name once the owner is gone,
          and the always read-only ones a full save writes (``registration_source``,
          ``cimd_expires_at``, and ``sharing_rules_accepted_at``);
        - the application became an AI assistant, or stopped being one,
          since it was read (#942): the client type and requested Scope
          Set it was read with belong to the other kind;
        - the save would change the owner to an Account that is deleted
          now: the data its deletion cleared could come back with it.

        Never saved in part: the Audit Event and the success message would
        name a change that was not made. A read-only field with the same
        value refuses nothing, and a stale value of a field that is still
        editable is saved as before.
        """
        # Account deletion's order (#633): the Account, then the
        # Organizer, then the application. A save that held the
        # application or the Organizer and then waited for an Account or
        # Organizer that a deletion holds would deadlock with it (the
        # deferred foreign key checks at commit take the same share locks
        # when the owner or the Organizer changes). The named owner first,
        # FOR KEY SHARE, kept for the check below. When it is the stored
        # owner, its deletion makes the save wait rather than deadlock,
        # and the check of the stored row below refuses whatever the
        # deletion made read-only.
        owner_kept = obj.user_id is None or _hold_undeleted_account(obj.user_id)
        # An Organizer deleted since the form checked it would fail the
        # foreign key check at commit, and the model refuses a closed one.
        if obj.organizer_id is not None and not _hold_organizer(obj.organizer_id):
            raise PermissionDenied
        # FOR NO KEY UPDATE: it waits for the FOR UPDATE that a review and
        # Account deletion take. The save's own UPDATE locks this row
        # anyway (FOR UPDATE when the unique client_id changes), after the
        # rows held above. The stored owner is read after it, in its own
        # query (never select_related: a join would return the owner as it
        # was before the wait).
        stored = (
            PartnerApplication.objects.select_for_update(no_key=True, of=("self",))
            .filter(pk=obj.pk)
            .first()
        )
        if stored is None:
            raise PermissionDenied
        if obj.is_assistant != stored.is_assistant:
            raise PermissionDenied
        readonly = set(self.get_readonly_fields(request, stored))
        for field in PartnerApplication._meta.concrete_fields:
            if (
                field.name in readonly
                and field.name not in NOT_IN_FULL_SAVE
                and field.value_from_object(obj) != field.value_from_object(stored)
            ):
                raise PermissionDenied
        # A new owner held above that a deletion cleared or removed.
        if obj.user_id != stored.user_id and not owner_kept:
            raise PermissionDenied

    def save_model(
        self,
        request: HttpRequest,
        obj: PartnerApplication,
        form: forms.ModelForm[PartnerApplication],
        change: bool,
    ) -> None:
        """Save a change only when the stored row still allows it
        (``_refuse_stale_save``), and an addition only when its owner
        Account was not deleted and its Organizer still exists (#633) and
        is open (#889): the form checked both before a deletion or a close
        in flight could commit, so each is held here, before the insert,
        in Account deletion's order (the Account, then the Organizer), and
        a deleted or closed one answers 403, writing nothing. Django's add and change views run
        this in their transaction, so the locks last until the save
        commits."""
        if change:
            self._refuse_stale_save(request, obj)
        else:
            if obj.user_id is not None and not _hold_undeleted_account(obj.user_id):
                raise PermissionDenied
            if obj.organizer_id is not None and not _hold_organizer(obj.organizer_id):
                raise PermissionDenied
        super().save_model(request, obj, form, change)

    def has_review_permission(self, request: HttpRequest) -> bool:
        """Django shows an action marked ``permissions=["review"]`` only
        when this is True. The service checks the actor again."""
        return request.user.has_perm(REVIEW_PERMISSION)

    def render_change_form(
        self,
        request: HttpRequest,
        context: dict[str, Any],
        add: bool = False,
        change: bool = False,
        form_url: str = "",
        obj: PartnerApplication | None = None,
    ) -> HttpResponse:
        """On a GET of an existing application's change page, keep the
        review version of ``obj``, the row the page is rendered from, in
        the session (#631), so an approving action from this session is
        refused if the application changed since. Never a row read again
        here: a save committed since the page loaded ``obj`` would count
        as seen. The page's short code shows the same version. A failed
        post keeps the version of the last GET."""
        if request.method == "GET" and obj is not None and obj.pk is not None:
            version = review_version(obj)
            # The form's instance is obj, so review_version_display shows it.
            setattr(obj, _SHOWN_VERSION_ATTRIBUTE, version)
            _remember_version(request, obj.pk, version)
        return super().render_change_form(
            request, context, add=add, change=change, form_url=form_url, obj=obj
        )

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

    @admin.display(description="Review version")
    def review_version_column(self, application: PartnerApplication) -> SafeString:
        """The short review version, and the full one in a hidden input
        inside the changelist form, which the approving actions post
        (#631). A digest: it shows no value of the application."""
        version = review_version(application)
        return format_html(
            '{}<input type="hidden" name="{}" value="{}">',
            version[:_SHORT_VERSION],
            _REVIEW_VERSION_FIELD.format(application.pk),
            version,
        )

    @admin.display(description="Review version")
    def review_version_display(self, application: PartnerApplication) -> str:
        """The short review version the list shows (#631), so a moderator
        can match a list row to the page they reviewed. On a GET, the
        version of the row the page was rendered from, which the session
        keeps (``render_change_form``). Otherwise from the stored row,
        read again: after a failed post the form's instance holds values
        that were never saved."""
        if application.pk is None:
            return "-"
        shown = getattr(application, _SHOWN_VERSION_ATTRIBUTE, None)
        if isinstance(shown, str):
            return shown[:_SHORT_VERSION]
        stored = PartnerApplication.objects.filter(pk=application.pk).first()
        if stored is None:
            return "-"
        return review_version(stored)[:_SHORT_VERSION]

    @admin.display(description="Open app review")
    def open_app_review(self, application: PartnerApplication) -> str | SafeString:
        """The open app review (#560), linked: the day it opened and its
        flag count. From ``get_queryset``'s annotations."""
        if application.pk is None:
            return "-"
        # mypy does not know the annotations of get_queryset.
        row: Any = application
        if row.app_review_hidden:
            return REVIEW_NOT_SHOWN
        if row.app_review_id is None:
            return NO_OPEN_REVIEW
        return format_html(
            '<a href="{}">Open since {} (UTC), flags counted: {}</a>',
            reverse(
                "admin:partners_applicationreview_change",
                args=[row.app_review_id],
                current_app=self.admin_site.name,
            ),
            row.app_review_opened_at.astimezone(UTC).date().isoformat(),
            row.app_review_flag_count,
        )

    @audited_by_service
    @admin.action(
        permissions=["review"],
        description="Approve selected (first approval for a platform)",
    )
    def approve_selected(
        self, request: HttpRequest, queryset: QuerySet[PartnerApplication]
    ) -> None:
        """Approve with the chosen Scope Set, or, with none chosen, the AI
        assistants in the selection (#942): any other row then gets the
        warning, once for the whole action when there is no assistant."""
        scope_set = _scope_set(request)
        blank = not request.POST.get("scope_set")
        if scope_set is None and not (
            blank and queryset.filter(is_assistant=True).exists()
        ):
            self.message_user(request, SCOPE_SET_PROBLEM, level=messages.WARNING)
            return

        def approve(
            application: PartnerApplication, actor: Any, reason: str
        ) -> ApprovalOutcome:
            if scope_set is None and not application.is_assistant:
                raise ApprovalRefused(SCOPE_SET_PROBLEM)
            return approve_application(
                application,
                actor=actor,
                scope_set=scope_set or ScopeSet.NONE,
                reason=reason,
                reviewed=_reviewed(request, application),
            )

        outcomes = self._apply(request, queryset, approve)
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
        results = self._apply(
            request,
            queryset,
            lambda app, actor, reason: unsuspend_application(
                app, actor=actor, reason=reason, reviewed=_reviewed(request, app)
            ),
        )
        count = results.count(True)
        if count:
            self.message_user(request, f"{count} application(s) unsuspended.")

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
    @admin.action(permissions=["review"], description="Mark as an AI assistant")
    def mark_assistant_selected(
        self, request: HttpRequest, queryset: QuerySet[PartnerApplication]
    ) -> None:
        self._apply_and_count(
            request,
            queryset,
            partial(set_assistant, assistant=True),
            "marked as an AI assistant",
        )

    @audited_by_service
    @admin.action(permissions=["review"], description="Mark as not an AI assistant")
    def unmark_assistant_selected(
        self, request: HttpRequest, queryset: QuerySet[PartnerApplication]
    ) -> None:
        self._apply_and_count(
            request,
            queryset,
            partial(set_assistant, assistant=False),
            "marked as not an AI assistant",
        )

    @audited_by_service
    @admin.action(
        permissions=["review"],
        description="Read the client ID metadata document (AI assistants)",
    )
    def read_client_document_selected(
        self, request: HttpRequest, queryset: QuerySet[PartnerApplication]
    ) -> None:
        """For one application at a time: each waits for another host."""
        if queryset.count() != 1:
            self.message_user(request, DOCUMENT_ONE_APPLICATION, messages.WARNING)
            return
        address = request.POST.get("client_document", "")
        results = self._apply(
            request,
            queryset,
            lambda app, actor, reason: read_client_document(
                app, actor=actor, address=address, reason=reason
            ),
        )
        if results == [True]:
            self.message_user(
                request,
                "1 application(s) updated from their client ID metadata document.",
            )
        elif results == [False]:
            self.message_user(request, DOCUMENT_UNCHANGED)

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
            lambda app, actor, reason: approve_linking(
                app, actor=actor, reason=reason, reviewed=_reviewed(request, app)
            ),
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
            lambda app, actor, reason: approve_direct(
                app, actor=actor, reason=reason, reviewed=_reviewed(request, app)
            ),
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


class OpenReviewFilter(admin.SimpleListFilter):
    """Open (not closed) or closed app reviews."""

    title = "open"
    parameter_name = "open"

    def lookups(self, request: HttpRequest, model_admin: Any) -> list[tuple[str, str]]:
        return [("yes", "Open"), ("no", "Closed")]

    def queryset(
        self, request: HttpRequest, queryset: QuerySet[ApplicationReview]
    ) -> QuerySet[ApplicationReview]:
        if self.value() in ("yes", "no"):
            return queryset.filter(closed_at__isnull=self.value() == "yes")
        return queryset


@admin.register(ApplicationReview)
class ApplicationReviewAdmin(admin.ModelAdmin[ApplicationReview]):
    """Applications back in the moderators' queue (#560). Read-only.

    Reviews of an application the viewer owns, or whose owning Organizer
    the viewer is a member of, are left out of the list, the change page,
    and the clear action (``get_queryset``). A moderator clears one with a
    typed reason (``apps.partners.approval.clear_application_review``), or
    suspends it, withdraws its direct submission, or revokes it with the
    actions of the Partner applications list. A review changes nothing on
    its own.
    """

    # The first column links the row's own page, so it must not be the
    # application's link: a link inside a link does not work.
    list_display = ("opened_at", "application_client_id", "flag_count", "is_open")
    list_filter = (OpenReviewFilter,)
    list_select_related = ("application",)
    search_fields = ("application__client_id",)
    ordering = ("-opened_at", "-pk")
    actions = ("clear_selected",)
    action_form = ReasonActionForm
    fields = (
        "application_client_id",
        "flag_count",
        "direct_matches",
        "opened_at",
        "closed_at",
        "close_rule",
    )
    readonly_fields = fields

    def get_queryset(self, request: HttpRequest) -> QuerySet[ApplicationReview]:
        reviews: QuerySet[ApplicationReview] = (
            super()
            .get_queryset(request)
            .exclude(_tied_q(request, "application__"))
            # For direct_matches, which gets no request.
            .annotate(
                viewer_sees_matches=Value(
                    request.user.has_perm(VIEW_MATCH_PERMISSION),
                    output_field=BooleanField(),
                )
            )
        )
        return reviews

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_change_permission(
        self, request: HttpRequest, obj: ApplicationReview | None = None
    ) -> bool:
        return False

    def has_delete_permission(
        self, request: HttpRequest, obj: ApplicationReview | None = None
    ) -> bool:
        return False

    def has_review_permission(self, request: HttpRequest) -> bool:
        """Django shows an action marked ``permissions=["review"]`` only
        when this is True. The service checks the actor again."""
        return request.user.has_perm(REVIEW_PERMISSION)

    @admin.display(description="Application", ordering="application__client_id")
    def application_client_id(self, review: ApplicationReview) -> SafeString:
        """The client id, linked to the application's page, never its name."""
        return format_html(
            '<a href="{}">{}</a>',
            reverse(
                "admin:partners_partnerapplication_change",
                args=[review.application_id],
                current_app=self.admin_site.name,
            ),
            review.application.client_id,
        )

    @admin.display(description="Direct matches")
    def direct_matches(self, review: ApplicationReview) -> str | SafeString:
        """The match list, filtered to the application's direct matches (no
        Event), for a viewer who may view matches. The match admin offers
        no submitter filter."""
        # mypy does not know the annotation of get_queryset.
        row: Any = review
        if not row.viewer_sees_matches:
            return "-"
        return format_html(
            '<a href="{}?{}">View the direct matches</a>',
            reverse("admin:matches_match_changelist", current_app=self.admin_site.name),
            urlencode(
                {
                    "submitted_by_application__id__exact": review.application_id,
                    "event__isnull": True,
                }
            ),
        )

    @admin.display(boolean=True, description="Open")
    def is_open(self, review: ApplicationReview) -> bool:
        return review.is_open

    @audited_by_service
    @admin.action(permissions=["review"], description="Clear selected app reviews")
    def clear_selected(
        self, request: HttpRequest, queryset: QuerySet[ApplicationReview]
    ) -> None:
        reason = action_reason(request)
        problem = reason_problem(reason, BLANK_CLEAR_REASON)
        if problem is not None:
            self.message_user(request, problem, level=messages.WARNING)
            return
        count = 0
        for review in queryset.select_related("application").order_by("pk"):
            try:
                if clear_application_review(review, actor=request.user, reason=reason):
                    count += 1
            except NotAllowedToReview as refused:
                # The client id only: the name may name a person.
                self.message_user(
                    request,
                    f"The review of {review.application.client_id} was not "
                    f"cleared: {refused}",
                    level=messages.WARNING,
                )
        if count:
            self.message_user(request, f"{count} app review(s) cleared.")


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
    # apps.audit.access records the Audit Events (#101).
    audited_by_service = True
    list_display = ("club", "application", "created_at")
    list_select_related = ("club", "application")
    raw_id_fields = ("club", "application")
    readonly_fields = ("created_at",)


class _ReadOnlyTokenAdmin(admin.ModelAdmin[Any]):
    """A token or grant the OAuth flows made: staff with its permission read
    it, and nobody adds, changes, or deletes one, superusers included.

    A revoke action, where the toolkit has one, is a superuser's. It records
    one ``admin.action`` Audit Event per row, as any admin action does.
    """

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_change_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False

    def has_delete_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False

    def has_revoke_permission(self, request: HttpRequest) -> bool:
        """Django shows an action marked ``permissions=["revoke"]`` only
        where this is True, and refuses it elsewhere."""
        user = request.user
        return user.is_active and user.is_superuser


@admin.register(get_access_token_model())
class ReadOnlyAccessTokenAdmin(_ReadOnlyTokenAdmin, AccessTokenAdmin):
    @admin.action(permissions=["revoke"], description="Revoke selected access tokens")
    def revoke_tokens(self, request: HttpRequest, queryset: QuerySet[Any]) -> None:
        super().revoke_tokens(request, queryset)


@admin.register(get_refresh_token_model())
class ReadOnlyRefreshTokenAdmin(_ReadOnlyTokenAdmin, RefreshTokenAdmin):
    @admin.action(permissions=["revoke"], description="Revoke selected refresh tokens")
    def revoke_tokens(self, request: HttpRequest, queryset: QuerySet[Any]) -> None:
        super().revoke_tokens(request, queryset)


@admin.register(get_grant_model())
class ReadOnlyGrantAdmin(_ReadOnlyTokenAdmin, GrantAdmin):
    pass


@admin.register(get_id_token_model())
class ReadOnlyIDTokenAdmin(_ReadOnlyTokenAdmin, IDTokenAdmin):
    pass
