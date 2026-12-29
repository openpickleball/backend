"""Admin for Clubs, Organizers, and Club Organizer Grants.

Verification is read-only on the change form. It changes only through the
verify and unverify actions, which call ``apps.clubs.services`` and are
shown only to Accounts with ``clubs.verify_organizer``. Both need a typed
reason (``ReasonActionForm``), which goes into the Audit Event. So does
"End new member holds" (#232), which calls
``apps.clubs.services.end_member_holds``. The verify action also takes
an optional "trial days" input for a longer trial (#371, ADR 0064) and
a required evidence level (#372): the Organizer's open Verification
Request must meet it, and an Organizer whose request does not is warned
by OPEN Code while the rest of the selection goes through. It takes an
optional request number too (#687): the row id of the request the
moderator read, shown on that request's page. It must be the open
request's, and it is needed once the Organizer withdrew one. The list
shows whether each Organizer is in its trial, and its page the trial
fields and progress (counts and a date only) and the accepted level.
The list also shows whether each is closed (#889), and the page of a
closed one is view-only: nobody renames it, gives it a member, or reopens
it, staff included.

Organizer Reports (#271) are read-only here. A moderator closes open
ones with the close action, which needs a typed reason and calls
``apps.clubs.reports.close_report``. The report admin leaves out every
report on an Organizer the viewer is a member of. The reporter is shown
only to Accounts with ``clubs.verify_organizer``, and only as their
Player's OPEN Code. The Organizer change page shows a read-only
"Moderator review" section from ``organizer_review`` to Accounts with
both ``clubs.verify_organizer`` and ``clubs.view_organizerreport`` that
are not members of that Organizer.

Clubs, Club Reports, and Club Picture Reports (#888, ADR 0171, #885, ADR
0172). A moderator renames, takes down, and puts back Clubs with actions
that need a typed reason (``apps.clubs.club_moderation``), and closes both
kinds of report with one (``apps.clubs.club_reports.close_club_report``,
``apps.clubs.club_picture_reports.close_club_picture_report``). Through an
open Club Picture Report they see the Club's current picture and remove it,
with or without a block of further uploads
(``apps.clubs.club_pictures.moderator_remove_club_picture``). None of it
works on a Club the viewer is an admin of, and no page tells them that it
was reported. No page shows, and no lookup finds, a picture's key or
version.

Organizer Verification Requests (#229) are read-only here, for Accounts
with ``clubs.view_organizerverificationrequest`` (the Moderator group),
leaving out requests on an Organizer the viewer is a member of. A
moderator verifies through the Organizer's verify action, which closes
the open request, or closes one without verifying with the close action,
which needs a typed reason and calls
``apps.clubs.verification_requests.close_verification_request``. The
request page shows every field of the structured form (#372), the old
statement, the automated check fields (#373), and a read-only moderator
checklist from ``evidence_level_met``, the rule ``verify_organizer``
uses, with the automated checks' results (#373): each event listing's
result by position, whether the submitting admin's verified address is
on the website host, repeat applicants by OPEN Code, and how many
earlier requests the Organizer withdrew (#687; after one, an open
request's page also says the verify action needs its number). These are
information only and change no evidence level, and the repeat applicants
leave out every Organizer the viewer is a member of. Outside the admin,
the Organizer's admin members with MFA read the open request's creation
time, form, website host, domain token, and check states and times
(``get_organizer_verification_request``,
``check_organizer_verification_request``, and
``update_organizer_verification_request``, #373, #470), never the
statement, the listing results, or the accepted level, and the
submitting admin's data export holds the form.

Moderator Questions and Re-reviews (#394). The request admin's "Ask the
organizer for more information" action takes the typed reason as the
question (``apps.clubs.verification_questions.ask_question``), and its
checklist shows the open question as escaped text with its answer-by
date. Re-reviews are read-only here, leaving out those on an Organizer
the viewer is a member of; a moderator clears open ones with a typed
reason (``apps.clubs.rereviews.clear_rereview``). The Organizer page's
"Moderator review" section shows the open re-review.
"""

from collections.abc import Callable, Sequence
from datetime import UTC
from functools import partial
from typing import Any

from django import forms
from django.contrib import admin, messages
from django.contrib.admin.actions import delete_selected as django_delete_selected
from django.contrib.admin.utils import unquote
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import QuerySet
from django.http import (
    Http404,
    HttpRequest,
    HttpResponse,
    HttpResponseNotAllowed,
    HttpResponseRedirect,
)
from django.urls import URLPattern, path, reverse
from django.utils.html import format_html, format_html_join
from django.utils.safestring import SafeString

from apps.audit.admin_access import AccessAuditAdminMixin
from apps.audit.admin_actions import (
    ReasonActionForm,
    action_reason,
    reason_problem,
)
from apps.audit.admin_audit import audited_by_service
from apps.clubs.club_moderation import (
    NotAllowedToModerate,
    put_back_club,
    rename_club,
    take_down_club,
)
from apps.clubs.club_picture_reports import close_club_picture_report
from apps.clubs.club_pictures import moderator_remove_club_picture
from apps.clubs.club_reports import close_club_report
from apps.clubs.models import (
    CLUB_MODERATION_FIELDS,
    MODERATE_CLUB_PERMISSION,
    REPORT_VIEW_PERMISSION,
    VERIFY_PERMISSION,
    Club,
    ClubOrganizerGrant,
    ClubPictureReport,
    ClubReport,
    ClubRole,
    EvidenceLevel,
    Organizer,
    OrganizerMember,
    OrganizerReport,
    OrganizerRereview,
    OrganizerVerificationRequest,
    VerifiedOrganizerDelete,
)
from apps.clubs.reports import NotAllowedToClose, close_report, organizer_review
from apps.clubs.rereviews import NotAllowedToClearRereview, clear_rereview
from apps.clubs.services import (
    MAX_TRIAL_DAYS,
    NotAllowedToEndHolds,
    NotAllowedToVerify,
    VerificationEvidenceRefused,
    end_member_holds,
    minimum_trial_days,
    unverify_organizer,
    verify_organizer,
)
from apps.clubs.trials import trial_progress
from apps.clubs.verification_checks import (
    RepeatApplicant,
    address_on_website,
    listing_reason_text,
    repeat_applicants,
)
from apps.clubs.verification_questions import (
    NotAllowedToAsk,
    QuestionRefused,
    answer_by,
    ask_question,
)
from apps.clubs.verification_requests import (
    NotAllowedToCloseRequest,
    close_verification_request,
    evidence_level_met,
    granted_club_codes,
    shared_admin_codes,
    withdrawn_before,
)
from apps.players.memberships import hold_players_of
from apps.players.models import Player
from apps.players.picture_api import review_response
from apps.players.pictures import PictureChanged, ReportClosed

BLANK_REASON = "Give a reason to verify or unverify organizers."
TRIAL_DAYS_PROBLEM = (
    "Give trial days as a whole number of at least the shortest trial for "
    "the evidence level, or leave it empty."
)
REQUEST_NUMBER_PROBLEM = (
    "Give the request number as a whole number, as the request's page shows "
    "it, or leave it empty."
)
# The digits of the largest row id.
_REQUEST_NUMBER_DIGITS = 19
EVIDENCE_LEVEL_PROBLEM = "Choose the evidence level you accept: strong or basic."
_TRIAL_DAYS_DIGITS = 5


class OrganizerActionForm(ReasonActionForm):
    """The reason, plus the evidence level (#372), the optional longer
    trial (#371), and the number of the request the moderator read (#687)
    for a verify.

    Not required or checked here (an invalid action form makes Django say
    only "No action selected."): the verify action checks them.
    """

    # A select, but a plain text field, so a posted value outside the
    # choices reaches the action's own check (and its warning).
    evidence_level = forms.CharField(
        required=False,
        label="Evidence level:",
        widget=forms.Select(choices=[("", "---------"), *EvidenceLevel.choices]),
    )

    trial_days = forms.CharField(
        required=False,
        label="Trial days:",
        widget=forms.TextInput(attrs={"size": 6}),
    )

    # Never filled in for the moderator: they copy it from the page of the
    # request they read (#687).
    request_number = forms.CharField(
        required=False,
        label="Request number:",
        widget=forms.TextInput(attrs={"size": 6}),
    )


def _evidence_level(request: HttpRequest) -> str | None:
    """The posted evidence level, or None when blank or not one of the two."""
    raw = request.POST.get("evidence_level", "")
    return raw if isinstance(raw, str) and raw in EvidenceLevel.values else None


def _trial_days(request: HttpRequest, evidence_level: str) -> tuple[int | None, bool]:
    """The posted trial days and whether they are acceptable.

    Empty gives (None, True): the shortest trial for the level applies. A
    value that is not a whole number from ``minimum_trial_days`` for
    ``evidence_level`` to ``MAX_TRIAL_DAYS`` gives (None, False).
    """
    raw = request.POST.get("trial_days", "")
    value = raw.strip() if isinstance(raw, str) else ""
    if not value:
        return None, True
    if not value.isascii() or not value.isdigit() or len(value) > _TRIAL_DAYS_DIGITS:
        return None, False
    days = int(value)
    if not minimum_trial_days(evidence_level) <= days <= MAX_TRIAL_DAYS:
        return None, False
    return days, True


def _request_number(request: HttpRequest) -> tuple[int | None, bool]:
    """The posted request number and whether it is usable (#687). Empty
    gives (None, True). Anything but ASCII digits, or more digits than a row
    id can have, gives (None, False)."""
    raw = request.POST.get("request_number", "")
    value = raw.strip() if isinstance(raw, str) else ""
    if not value:
        return None, True
    if (
        not value.isascii()
        or not value.isdigit()
        or len(value) > _REQUEST_NUMBER_DIGITS
    ):
        return None, False
    return int(value), True


BLANK_CLUB_REASON = "Give a reason to change clubs."
ONE_CLUB_TO_RENAME = "Select one club to rename."
BLANK_CLOSE_REASON = "Give a reason to close reports."
BLANK_REQUEST_CLOSE_REASON = "Give a reason to close verification requests."
BLANK_QUESTION = "Write the question to ask in the reason box."
BLANK_CLEAR_REASON = "Give a reason to clear re-reviews."
BLANK_HOLD_REASON = "Give a reason to end new member holds."
REVIEW_FIELD = "moderator_review"


class ClubReasonActionForm(ReasonActionForm):
    """The reason for an action on a Club or its reports (#888). It goes
    into an Audit Event, which never holds a Club's name."""

    reason = forms.CharField(
        required=False,
        label="Reason (without the club's name):",
        widget=forms.TextInput(attrs={"size": 40}),
    )


class ClubActionForm(ClubReasonActionForm):
    """The reason, plus the new name for a rename (#888). Checked by the
    actions, as in ``OrganizerActionForm``."""

    new_name = forms.CharField(
        required=False,
        label="New name (to rename):",
        widget=forms.TextInput(attrs={"size": 30}),
    )


class OrganizerMemberInline(admin.TabularInline[OrganizerMember, Organizer]):
    model = OrganizerMember
    extra = 0
    autocomplete_fields = ("account",)
    # The New Member Hold (#232): set only by an accepted invite, ended
    # early only by the "End new member holds" action.
    readonly_fields = ("hold_ends_at",)


class ClubRoleInline(admin.TabularInline[ClubRole, Club]):
    model = ClubRole
    extra = 0
    autocomplete_fields = ("account",)


@admin.register(Club)
class ClubAdmin(AccessAuditAdminMixin, admin.ModelAdmin[Club]):
    """Clubs. A moderator only views one, and renames, takes down, and puts
    back Clubs with the actions (#888, ADR 0171), through
    ``apps.clubs.club_moderation``. The name of an existing Club changes
    only there, so no form save writes an old name back.

    Nothing here tells an Account that is an admin of a Club that somebody
    reported it: it gets no delete page for that Club, since a report blocks
    a delete and Django's page would say so.
    """

    list_display = ("public_code", "name", "city", "region", "is_taken_down")
    search_fields = ("public_code", "name")
    inlines = (ClubRoleInline,)
    actions = (
        "rename_selected",
        "take_down_selected",
        "put_back_selected",
        "delete_selected",
    )
    action_form = ClubActionForm

    def get_readonly_fields(
        self, request: HttpRequest, obj: Club | None = None
    ) -> tuple[str, ...]:
        fields = (
            "public_code",
            *CLUB_MODERATION_FIELDS,
            "has_picture",
            "picture_upload_blocked",
        )
        return fields if obj is None else ("name", *fields)

    def lookup_allowed(self, lookup: str, value: str, request: HttpRequest) -> bool:
        """Refuse every lookup on the picture (Django answers 400): one such
        as ``picture_key__startswith`` would find out the stored key."""
        if lookup.startswith("picture_"):
            return False
        return super().lookup_allowed(lookup, value, request)

    def save_model(
        self,
        request: HttpRequest,
        obj: Club,
        form: forms.ModelForm[Club],
        change: bool,
    ) -> None:
        """Write only what the form changed, so a value somebody else
        changed after the form loaded the Club stays."""
        if not change:
            super().save_model(request, obj, form, change)
        elif form.changed_data:
            obj.save(update_fields=form.changed_data)

    def delete_model(self, request: HttpRequest, obj: Club) -> None:
        with transaction.atomic():
            hold_players_of([obj.pk])
            super().delete_model(request, obj)

    def delete_queryset(self, request: HttpRequest, queryset: QuerySet[Club]) -> None:
        with transaction.atomic():
            hold_players_of(queryset.values_list("pk", flat=True))
            super().delete_queryset(request, queryset)

    def has_delete_permission(
        self, request: HttpRequest, obj: Club | None = None
    ) -> bool:
        if obj is not None and _is_club_admin(request, obj.pk):
            return False
        return super().has_delete_permission(request, obj)

    def get_deleted_objects(
        self, objs: Sequence[Club] | QuerySet[Club], request: HttpRequest
    ) -> tuple[list[Any], dict[str, int], set[str], list[Any]]:
        """Refuse a selection with a Club the viewer is an admin of, with
        the same answer whether or not it has a report."""
        if any(_is_club_admin(request, club.pk) for club in objs):
            return [], {}, {str(self.opts.verbose_name)}, []
        to_delete, model_count, perms_needed, protected = super().get_deleted_objects(
            objs, request
        )
        return to_delete, model_count, perms_needed, list(protected)

    def has_moderate_permission(self, request: HttpRequest) -> bool:
        """Django shows an action marked ``permissions=["moderate"]`` only
        when this is True."""
        return request.user.has_perm(MODERATE_CLUB_PERMISSION)

    @admin.display(boolean=True, description="Has a picture")
    def has_picture(self, club: Club) -> bool:
        # Never the picture, its key, or its address: a moderator sees a
        # reported picture only in its report (#885).
        return bool(club.picture_key)

    @admin.display(boolean=True, description="Taken down")
    def is_taken_down(self, club: Club) -> bool:
        return club.taken_down_at is not None

    @audited_by_service
    @admin.action(permissions=["moderate"], description="Rename the selected club")
    def rename_selected(self, request: HttpRequest, queryset: QuerySet[Club]) -> None:
        if queryset.count() != 1:
            self.message_user(request, ONE_CLUB_TO_RENAME, level=messages.WARNING)
            return
        name = request.POST.get("new_name", "")
        for club in self._apply(request, queryset, partial(rename_club, name=name)):
            # Never the name: a message may outlive this page.
            self.message_user(request, f"{club.public_code} was renamed.")

    @audited_by_service
    @admin.action(permissions=["moderate"], description="Take down selected clubs")
    def take_down_selected(
        self, request: HttpRequest, queryset: QuerySet[Club]
    ) -> None:
        if changed := self._apply(request, queryset, take_down_club):
            self.message_user(request, f"{len(changed)} club(s) taken down.")

    @audited_by_service
    @admin.action(permissions=["moderate"], description="Put back selected clubs")
    def put_back_selected(self, request: HttpRequest, queryset: QuerySet[Club]) -> None:
        if changed := self._apply(request, queryset, put_back_club):
            self.message_user(request, f"{len(changed)} club(s) put back.")

    def _apply(
        self,
        request: HttpRequest,
        queryset: QuerySet[Club],
        change: Callable[..., bool],
    ) -> list[Club]:
        """Run ``change`` on each Club, warn about each it did not change by
        OPEN Code and fixed text, and return the changed ones."""
        reason = action_reason(request)
        problem = reason_problem(reason, BLANK_CLUB_REASON)
        if problem is not None:
            self.message_user(request, problem, level=messages.WARNING)
            return []
        changed = []
        for club in queryset.order_by("pk"):
            try:
                if change(club.pk, actor=request.user, reason=reason):
                    changed.append(club)
                    continue
                refused = "was not changed: there is nothing to change."
            except NotAllowedToModerate:
                refused = "was not changed: you may not change it."
            except ValidationError as error:
                # Only a rename. The model's messages never hold the value.
                refused = f"was not renamed: {' '.join(error.messages)}"
            except Club.DoesNotExist:
                refused = "was not changed: it no longer exists."
            self.message_user(
                request, f"{club.public_code} {refused}", level=messages.WARNING
            )
        return changed


@admin.register(ClubOrganizerGrant)
class ClubOrganizerGrantAdmin(
    AccessAuditAdminMixin, admin.ModelAdmin[ClubOrganizerGrant]
):
    """A Club's consent for an Organizer to name it (ADR 0021).

    Staff manage grants here; a Club's admins manage their own through
    Club self-service (``apps.clubs.club_self_service``, #230).
    """

    # apps.audit.access records the Audit Events (#101).
    audited_by_service = True
    list_display = ("club", "organizer", "created_at")
    list_select_related = ("club", "organizer")
    raw_id_fields = ("club", "organizer")
    readonly_fields = ("created_at",)


@admin.register(Organizer)
class OrganizerAdmin(AccessAuditAdminMixin, admin.ModelAdmin[Organizer]):
    list_display = ("public_code", "name", "is_verified", "in_trial", "is_closed")
    readonly_fields = (
        "public_code",
        "verified_at",
        "verified_by",
        "trial_ended_at",
        "trial_days",
        "trial_progress_display",
        "evidence_level",
        # The public listing consent (#539): only an admin member's opt-in
        # and Account deletion change it.
        "listed",
        # Only an admin member's close sets it (#889).
        "closed_at",
    )
    search_fields = ("public_code", "name")
    inlines = (OrganizerMemberInline,)
    actions = (
        "verify_selected",
        "unverify_selected",
        "end_member_holds_selected",
        "delete_selected",
    )
    action_form = OrganizerActionForm

    def has_change_permission(
        self, request: HttpRequest, obj: Organizer | None = None
    ) -> bool:
        """Never on a closed Organizer (#889): Django then shows its page
        view-only, its members included, and refuses a post."""
        if obj is not None and obj.is_closed:
            return False
        return super().has_change_permission(request, obj)

    def save_model(
        self,
        request: HttpRequest,
        obj: Organizer,
        form: forms.ModelForm[Organizer],
        change: bool,
    ) -> None:
        """Refuse a change of an Organizer that was closed after the form
        loaded it (#889). The lock is kept until the save commits, so a
        close at the same moment runs before this check or after the save."""
        if change:
            # Not a filter on closed_at: an open row would not be locked.
            stored = (
                Organizer.objects.select_for_update()
                .filter(pk=obj.pk)
                .values_list("closed_at", flat=True)
                .first()
            )
            if stored is not None:
                raise PermissionDenied
        super().save_model(request, obj, form, change)

    def _shows_review(self, request: HttpRequest, obj: Organizer | None) -> bool:
        # Never to a member of the Organizer: its open reports would tell
        # the Organizer it was reported, and when.
        return (
            obj is not None
            and self.has_verify_permission(request)
            # Its links open the report admin, which needs this.
            and request.user.has_perm(REPORT_VIEW_PERMISSION)
            and not _is_member(request, obj.pk)
        )

    def get_readonly_fields(
        self, request: HttpRequest, obj: Organizer | None = None
    ) -> tuple[str, ...]:
        fields = tuple(super().get_readonly_fields(request, obj))
        if self._shows_review(request, obj):
            fields += (REVIEW_FIELD,)
        return fields

    def get_fields(
        self, request: HttpRequest, obj: Organizer | None = None
    ) -> list[str | list[str] | tuple[str, ...]]:
        # The review has a fieldset of its own (get_fieldsets).
        return [f for f in super().get_fields(request, obj) if f != REVIEW_FIELD]

    def get_fieldsets(self, request: HttpRequest, obj: Organizer | None = None) -> Any:
        fieldsets = list(super().get_fieldsets(request, obj))
        if self._shows_review(request, obj):
            fieldsets.append(("Moderator review", {"fields": (REVIEW_FIELD,)}))
        return fieldsets

    @admin.display(description="Review")
    def moderator_review(self, organizer: Organizer) -> SafeString:
        """The open reports and the recent dispute counts (#271).

        Reasons, dates, links, and counts only: never a reporter, a name,
        or an email.
        """
        review = organizer_review(organizer)
        reports = format_html_join(
            "",
            '<li><a href="{}">{}</a>, {}</li>',
            (
                (
                    reverse(
                        "admin:clubs_organizerreport_change",
                        args=[report.pk],
                        current_app=self.admin_site.name,
                    ),
                    report.get_reason_display(),
                    report.created_at.date().isoformat(),
                )
                for report in review.open_reports
            ),
        )
        counts = format_html_join(
            "",
            "<li>{}: {}</li>",
            (
                ("Disputes opened", review.disputes_opened),
                ("Disputes withdrawn", review.disputes_withdrawn),
                ("Disputes resolved as confirmed", review.disputes_confirmed),
                ("Disputes resolved as voided", review.disputes_voided),
                ("Disputes expired", review.disputes_expired),
                ("Void disputes opened", review.void_disputes_opened),
                ("Void disputes withdrawn", review.void_disputes_withdrawn),
                ("Void disputes upheld", review.void_disputes_upheld),
                (
                    "Voids reversed after a dispute",
                    review.void_disputes_reversed,
                ),
                ("Void disputes expired", review.void_disputes_expired),
                ("Signal flags", review.signal_flags),
            ),
        )
        return format_html(
            "<p>{}</p><p>Open reports: {}</p><ul>{}</ul>"
            "<p>On this organizer's events' matches, in the last {} days:</p>"
            "<ul>{}</ul>",
            self._open_rereview(organizer),
            len(review.open_reports),
            reports,
            review.window_days,
            counts,
        )

    def _open_rereview(self, organizer: Organizer) -> SafeString:
        """The open re-review (#394): why and when it opened, and the flag
        count, with a link to the re-review admin; or none."""
        rereview = organizer.rereviews.filter(closed_at__isnull=True).first()
        if rereview is None:
            return format_html("{}", "Open re-review: none")
        flags = (
            f", flags counted: {rereview.flag_count}"
            if rereview.flag_count is not None
            else ""
        )
        return format_html(
            'Open re-review: <a href="{}">{}</a>, opened {}{}',
            reverse(
                "admin:clubs_organizerrereview_change",
                args=[rereview.pk],
                current_app=self.admin_site.name,
            ),
            rereview.get_trigger_display(),
            rereview.opened_at.date().isoformat(),
            flags,
        )

    def get_deleted_objects(
        self, objs: Sequence[Organizer] | QuerySet[Organizer], request: HttpRequest
    ) -> tuple[list[Any], dict[str, int], set[str], list[Any]]:
        """Mark every verified Organizer as protected.

        The delete view and ``delete_selected`` then show "Cannot delete"
        and delete, log, and report nothing. Unverify it first: that
        records an Audit Event, which a delete would not.
        """
        to_delete, model_count, perms_needed, protected = super().get_deleted_objects(
            objs, request
        )
        protected = list(protected)
        for organizer in objs:
            if organizer.is_verified:
                # The OPEN Code only: the name may be a person's.
                protected.append(
                    f"Organizer {organizer.public_code} is verified: unverify it first."
                )
        return to_delete, model_count, perms_needed, protected

    def delete_queryset(
        self, request: HttpRequest, queryset: QuerySet[Organizer]
    ) -> None:
        """Delete the selection, or nothing if any of it is now verified.

        ``get_deleted_objects`` checked earlier, but a row can be verified
        between that read and this delete, so lock the rows and check
        again. A refusal raises, and ``delete_selected`` rolls back.
        """
        with transaction.atomic():
            pks = list(queryset.values_list("pk", flat=True))
            locked = Organizer.objects.select_for_update().filter(pk__in=pks)
            verified = [o.public_code for o in locked.order_by("pk") if o.is_verified]
            if verified:
                raise VerifiedOrganizerDelete(verified)
            super().delete_queryset(request, queryset)

    @admin.action(
        permissions=["delete"],
        description=django_delete_selected.short_description,  # type: ignore[attr-defined]
    )
    def delete_selected(
        self, request: HttpRequest, queryset: QuerySet[Organizer]
    ) -> HttpResponse | None:
        """Django's delete_selected, in one transaction.

        A refusal from ``delete_queryset`` then also rolls back the
        deletion log entries, and shows a warning instead of a 500.
        """
        try:
            with transaction.atomic():
                response: HttpResponse | None = django_delete_selected(
                    self, request, queryset
                )
                return response
        except VerifiedOrganizerDelete as refused:
            self._warn_verified(request, refused.public_codes)
            return None

    def delete_view(
        self, request: HttpRequest, object_id: str, extra_context: Any = None
    ) -> HttpResponse:
        """Django's delete view, with a refusal shown as a warning.

        ``Organizer.delete()`` refuses a row that is verified when it is
        locked. Django's view runs in a transaction, so the refusal also
        rolls back its deletion log entry.
        """
        try:
            return super().delete_view(request, object_id, extra_context)
        except VerifiedOrganizerDelete as refused:
            self._warn_verified(request, refused.public_codes)
            return HttpResponseRedirect(
                reverse(
                    "admin:clubs_organizer_change",
                    args=[object_id],
                    current_app=self.admin_site.name,
                )
            )

    def _warn_verified(self, request: HttpRequest, public_codes: list[str]) -> None:
        for code in public_codes:
            # The OPEN Code only: the name may be a person's.
            self.message_user(
                request,
                f"{code} was not deleted: it is verified. Unverify it first.",
                level=messages.WARNING,
            )

    def has_verify_permission(self, request: HttpRequest) -> bool:
        """Django shows an action marked ``permissions=["verify"]`` only
        when this is True.
        """
        return request.user.has_perm(VERIFY_PERMISSION)

    @admin.display(boolean=True, description="Verified")
    def is_verified(self, organizer: Organizer) -> bool:
        return organizer.is_verified

    @admin.display(boolean=True, description="In trial")
    def in_trial(self, organizer: Organizer) -> bool:
        return organizer.in_trial

    @admin.display(boolean=True, description="Closed")
    def is_closed(self, organizer: Organizer) -> bool:
        return organizer.is_closed

    @admin.display(description="Trial progress")
    def trial_progress_display(self, organizer: Organizer) -> str:
        """Counts and a date only (#371, ADR 0064)."""
        progress = trial_progress(organizer)
        if not progress.in_trial or progress.earliest_end is None:
            return "-"
        return (
            f"{progress.confirmed_matches} of {progress.matches_required} trial "
            "matches confirmed; earliest end "
            f"{progress.earliest_end.astimezone(UTC).date().isoformat()} (UTC)"
        )

    @audited_by_service
    @admin.action(permissions=["verify"], description="Verify selected organizers")
    def verify_selected(
        self, request: HttpRequest, queryset: QuerySet[Organizer]
    ) -> None:
        """Verify the selection on the chosen evidence level (#372), with
        the optional longer trial (#371), on the request whose number the
        moderator gave (#687; needed only after a withdrawal)."""
        evidence_level = _evidence_level(request)
        if evidence_level is None:
            self.message_user(request, EVIDENCE_LEVEL_PROBLEM, level=messages.WARNING)
            return
        trial_days, acceptable = _trial_days(request, evidence_level)
        if not acceptable:
            self.message_user(request, TRIAL_DAYS_PROBLEM, level=messages.WARNING)
            return
        reviewed_request, usable = _request_number(request)
        if not usable:
            self.message_user(request, REQUEST_NUMBER_PROBLEM, level=messages.WARNING)
            return
        self._apply(
            request,
            queryset,
            partial(
                verify_organizer,
                evidence_level=evidence_level,
                trial_days=trial_days,
                reviewed_request=reviewed_request,
            ),
            "verified",
        )

    @audited_by_service
    @admin.action(
        permissions=["verify"], description="Remove verification from selected"
    )
    def unverify_selected(
        self, request: HttpRequest, queryset: QuerySet[Organizer]
    ) -> None:
        self._apply(request, queryset, unverify_organizer, "unverified")

    @audited_by_service
    @admin.action(permissions=["verify"], description="End new member holds")
    def end_member_holds_selected(
        self, request: HttpRequest, queryset: QuerySet[Organizer]
    ) -> None:
        """End the New Member Holds of the selected Organizers (#232)."""
        reason = action_reason(request)
        problem = reason_problem(reason, BLANK_HOLD_REASON)
        if problem is not None:
            self.message_user(request, problem, level=messages.WARNING)
            return
        count = 0
        for organizer in queryset.order_by("pk"):
            try:
                count += end_member_holds(organizer, actor=request.user, reason=reason)
            except NotAllowedToEndHolds:
                # The OPEN Code only: the name may be a person's.
                self.message_user(
                    request,
                    f"{organizer.public_code} was not changed: you may not end "
                    "its new member holds.",
                    level=messages.WARNING,
                )
            except Organizer.DoesNotExist:
                self.message_user(
                    request,
                    f"{organizer.public_code} was not changed: it no longer exists.",
                    level=messages.WARNING,
                )
        if count:
            self.message_user(request, f"{count} new member hold(s) ended.")

    def _apply(
        self,
        request: HttpRequest,
        queryset: QuerySet[Organizer],
        change: Callable[..., Organizer],
        done: str,
    ) -> None:
        reason = action_reason(request)
        problem = reason_problem(reason, BLANK_REASON)
        if problem is not None:
            self.message_user(request, problem, level=messages.WARNING)
            return
        count = 0
        for organizer in queryset.order_by("pk"):
            try:
                result = change(organizer, actor=request.user, reason=reason)
            except NotAllowedToVerify:
                # The OPEN Code only: the name may be a person's.
                self.message_user(
                    request,
                    f"{organizer.public_code} was not changed: you may not "
                    "verify or unverify it.",
                    level=messages.WARNING,
                )
                continue
            except VerificationEvidenceRefused as refused:
                # The OPEN Code and the fixed reason only.
                self.message_user(
                    request,
                    f"{organizer.public_code} was not verified: {refused}",
                    level=messages.WARNING,
                )
                continue
            except Organizer.DoesNotExist:
                # Deleted after the action loaded it. The OPEN Code only.
                self.message_user(
                    request,
                    f"{organizer.public_code} was not changed: it no longer exists.",
                    level=messages.WARNING,
                )
                continue
            # Only what this call changed: the row may have been changed by
            # someone else after the changelist loaded it.
            if result.verification_changed:
                count += 1
        if count:
            self.message_user(request, f"{count} organizer(s) {done}.")


def _club_codes(request: OrganizerVerificationRequest) -> list[str]:
    codes = request.club_codes if isinstance(request.club_codes, list) else []
    return [str(code) for code in codes]


def _checked_at(at: Any) -> str:
    return f", {at.astimezone(UTC).isoformat()} (UTC)" if at is not None else ""


# The viewing Account, set on the request row this admin page loaded
# (``get_object``), so the checklist can leave out the viewer's own
# Organizers. Never on a shared object.
_VIEWER_ATTRIBUTE = "_checklist_viewer"

_ON_DOMAIN_TEXT = {
    True: "on the organizer's domain",
    False: "not on the organizer's domain",
    None: "no domain to compare",
}


def _listing_line(result: object) -> tuple[str, str, str, str]:
    """One stored listing result as plain text, by fixed values only."""
    stored = result if isinstance(result, dict) else {}
    position = stored.get("position")
    outcome = stored.get("result")
    on_domain = stored.get("on_domain")
    return (
        str(position) if isinstance(position, int) else "unknown",
        outcome if outcome in {"passed", "failed"} else "unknown",
        listing_reason_text(stored),
        _ON_DOMAIN_TEXT.get(on_domain, "unknown")
        if on_domain is None or isinstance(on_domain, bool)
        else "unknown",
    )


def _listing_results(request: OrganizerVerificationRequest) -> SafeString:
    """Each event listing's last check result, by position (#373)."""
    results = (
        request.listing_results if isinstance(request.listing_results, list) else []
    )
    if not results:
        return SafeString("")
    return format_html(
        "<li>Listing results:<ul>{}</ul></li>",
        format_html_join(
            "",
            "<li>Listing {}: {}, {}; {}</li>",
            (_listing_line(result) for result in results),
        ),
    )


def _matched_by(applicant: RepeatApplicant) -> str:
    if applicant.by_domain and applicant.by_member:
        return "domain and member"
    return "domain" if applicant.by_domain else "member"


def _repeat_applicants(request: OrganizerVerificationRequest) -> SafeString:
    """Other Organizers, by OPEN Code only, that share the domain or a
    member and were refused, unverified, or reported (#373), leaving out
    every Organizer the viewing Account is a member of. With no viewer
    known, none is listed."""
    viewer = getattr(request, _VIEWER_ATTRIBUTE, None)
    if viewer is None:
        return format_html("<li>{}</li>", "Repeat applicants: not shown")
    applicants = repeat_applicants(request, viewer=viewer)
    if not applicants:
        return format_html("<li>{}</li>", "Repeat applicants: none found")
    return format_html(
        "<li>Repeat applicants:<ul>{}</ul></li>",
        format_html_join(
            "",
            "<li>{}: {}; matched by {}</li>",
            (
                (
                    applicant.organizer,
                    ", ".join(
                        name
                        for name, flagged in (
                            ("refused", applicant.refused),
                            ("unverified", applicant.unverified),
                            ("reported", applicant.reported),
                        )
                        if flagged
                    ),
                    _matched_by(applicant),
                )
                for applicant in applicants
            ),
        ),
    )


def _withdrawals(request: OrganizerVerificationRequest) -> SafeString:
    """How many earlier requests the Organizer withdrew (#687). A withdrawal
    is no refusal, but after one the verify action needs the number of the
    request the moderator read, so an open request says so."""
    count = withdrawn_before(request)
    line = format_html("<li>Earlier requests this organizer withdrew: {}</li>", count)
    if not count or not request.is_open:
        return line
    return format_html(
        "{}<li>To verify, select only this organizer and give this request "
        "number: {}</li>",
        line,
        request.pk,
    )


def _questions(request: OrganizerVerificationRequest) -> SafeString:
    """The open Moderator Question (#394), its note as escaped text, and
    how many were answered. On a closed request an unanswered question is
    not open: it shows with its time only, no answer-by date."""
    questions = list(request.questions.order_by("pk"))
    answered = sum(1 for question in questions if not question.is_open)
    unanswered = next((q for q in questions if q.is_open), None)
    if unanswered is not None and request.closed_at is not None:
        line = format_html(
            "<li>Unanswered question asked {} (UTC): {}</li>",
            unanswered.asked_at.astimezone(UTC).isoformat(),
            unanswered.note,
        )
    elif unanswered is None:
        line = format_html("<li>{}</li>", "No open question")
    else:
        open_question = unanswered
        line = format_html(
            "<li>Open question asked {} (UTC). Answer by {} (UTC): {}</li>",
            open_question.asked_at.astimezone(UTC).isoformat(),
            answer_by(open_question).astimezone(UTC).isoformat(),
            open_question.note,
        )
    return format_html("{}<li>Questions answered: {}</li>", line, answered)


def _member_organizer_ids(request: HttpRequest) -> QuerySet[OrganizerMember, Any]:
    """The Organizers the signed-in Account is a member of, as a subquery."""
    return OrganizerMember.objects.filter(account_id=request.user.pk).values(
        "organizer_id"
    )


def _is_member(request: HttpRequest, organizer_id: int) -> bool:
    return OrganizerMember.objects.filter(
        account_id=request.user.pk, organizer_id=organizer_id
    ).exists()


def _is_club_admin(request: HttpRequest, club_id: int) -> bool:
    return ClubRole.objects.filter(account_id=request.user.pk, club_id=club_id).exists()


class OpenReportFilter(admin.SimpleListFilter):
    """Open (not closed) or closed reports."""

    title = "open"
    parameter_name = "open"

    def lookups(self, request: HttpRequest, model_admin: Any) -> list[tuple[str, str]]:
        return [("yes", "Open"), ("no", "Closed")]

    def queryset(self, request: HttpRequest, queryset: QuerySet[Any]) -> QuerySet[Any]:
        if self.value() == "yes":
            return queryset.filter(closed_at__isnull=True)
        if self.value() == "no":
            return queryset.filter(closed_at__isnull=False)
        return queryset


@admin.register(OrganizerReport)
class OrganizerReportAdmin(admin.ModelAdmin[OrganizerReport]):
    """Reports of verified Organizers to moderators (#271). Read-only.

    Reports on an Organizer the viewer is a member of are left out of the
    list, the change page, and the close action (``get_queryset``). The
    reporter's Account is never shown: ``User.__str__`` is its email.
    Accounts with ``clubs.verify_organizer`` see the reporter's Player's
    OPEN Code; others see no reporter at all. No lookup on the reporter
    is allowed.
    """

    list_display = ("organizer_code", "reason", "created_at", "is_open")
    list_filter = (OpenReportFilter, "reason")
    list_select_related = ("organizer",)
    search_fields = ("organizer__public_code",)
    ordering = ("-created_at", "-pk")
    actions = ("close_selected",)
    action_form = ReasonActionForm

    def get_queryset(self, request: HttpRequest) -> QuerySet[OrganizerReport]:
        """Every report except those on an Organizer the viewer is a member
        of, so a member never reaches who reported it: not in the list, the
        change page, or the close action.
        """
        return (
            super()
            .get_queryset(request)
            .exclude(organizer_id__in=_member_organizer_ids(request))
        )

    def lookup_allowed(self, lookup: str, value: str, request: HttpRequest) -> bool:
        """Refuse every lookup on the reporter (Django answers 400), so no
        one lists the reports one Account made by its row id.
        """
        if lookup.startswith("reporter"):
            return False
        return super().lookup_allowed(lookup, value, request)

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_change_permission(
        self, request: HttpRequest, obj: OrganizerReport | None = None
    ) -> bool:
        return False

    def has_delete_permission(
        self, request: HttpRequest, obj: OrganizerReport | None = None
    ) -> bool:
        return False

    def has_verify_permission(self, request: HttpRequest) -> bool:
        """Django shows an action marked ``permissions=["verify"]`` only
        when this is True.
        """
        return request.user.has_perm(VERIFY_PERMISSION)

    def get_fields(
        self, request: HttpRequest, obj: OrganizerReport | None = None
    ) -> tuple[str, ...]:
        fields: tuple[str, ...] = (
            "organizer_code",
            "reason",
            "created_at",
            "closed_at",
        )
        if self.has_verify_permission(request) and (
            obj is None or not _is_member(request, obj.organizer_id)
        ):
            fields += ("reporter_player",)
        return fields

    def get_readonly_fields(
        self, request: HttpRequest, obj: OrganizerReport | None = None
    ) -> tuple[str, ...]:
        return self.get_fields(request, obj)

    @admin.display(description="Organizer", ordering="organizer__public_code")
    def organizer_code(self, report: OrganizerReport) -> str:
        return report.organizer.public_code

    @admin.display(boolean=True, description="Open")
    def is_open(self, report: OrganizerReport) -> bool:
        return report.is_open

    @admin.display(description="Reporter's player")
    def reporter_player(self, report: OrganizerReport) -> str:
        """The reporter's Player's OPEN Code, never the Account's email."""
        code = (
            Player.objects.filter(account_id=report.reporter_id)
            .values_list("public_code", flat=True)
            .first()
        )
        return code or "-"

    @audited_by_service
    @admin.action(permissions=["verify"], description="Close selected reports")
    def close_selected(
        self, request: HttpRequest, queryset: QuerySet[OrganizerReport]
    ) -> None:
        reason = action_reason(request)
        problem = reason_problem(reason, BLANK_CLOSE_REASON)
        if problem is not None:
            self.message_user(request, problem, level=messages.WARNING)
            return
        count = 0
        for report in queryset.select_related("organizer").order_by("pk"):
            # Built here, not from str(report), which names no Organizer.
            # The OPEN Code only: the name may be a person's.
            label = f"Report on {report.organizer.public_code}"
            try:
                if close_report(report, actor=request.user, reason=reason):
                    count += 1
            except NotAllowedToClose:
                self.message_user(
                    request,
                    f"{label} was not closed: you may not close it.",
                    level=messages.WARNING,
                )
            except OrganizerReport.DoesNotExist:
                # Removed with its Account after the action loaded it.
                self.message_user(
                    request,
                    f"{label} was not closed: it no longer exists.",
                    level=messages.WARNING,
                )
        if count:
            self.message_user(request, f"{count} report(s) closed.")


class _ClubReportAdmin[Report: ClubReport | ClubPictureReport](
    admin.ModelAdmin[Report]
):
    """What the admins of the two kinds of report on a Club share (#888,
    #885). Read-only, like ``OrganizerReportAdmin``.

    Reports on a Club the viewer is an admin of are left out everywhere.
    Only Accounts with ``clubs.moderate_club`` see the reporter, as their
    Player's OPEN Code. No lookup on the reporter is allowed.
    """

    list_display = ("club_code", "reason", "created_at", "is_open")
    list_filter = (OpenReportFilter, "reason")
    list_select_related = ("club",)
    search_fields = ("club__public_code",)
    ordering = ("-created_at", "-pk")
    actions: Sequence[str] = ("close_selected",)
    action_form = ClubReasonActionForm

    def close_report(self, request: HttpRequest, report: Report, reason: str) -> bool:
        """Close one report through its service."""
        raise NotImplementedError

    def get_queryset(self, request: HttpRequest) -> QuerySet[Report]:
        """Every report except those on a Club the viewer is an admin of."""
        own = ClubRole.objects.filter(account_id=request.user.pk).values("club_id")
        return super().get_queryset(request).exclude(club_id__in=own)

    def lookup_allowed(self, lookup: str, value: str, request: HttpRequest) -> bool:
        """Refuse every lookup on the reporter, and on the version of a
        reported picture (Django answers 400)."""
        if lookup.startswith(("reporter", "picture_")):
            return False
        return super().lookup_allowed(lookup, value, request)

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_change_permission(
        self, request: HttpRequest, obj: Report | None = None
    ) -> bool:
        return False

    def has_delete_permission(
        self, request: HttpRequest, obj: Report | None = None
    ) -> bool:
        return False

    def has_moderate_permission(self, request: HttpRequest) -> bool:
        """For actions marked ``permissions=["moderate"]``."""
        return request.user.has_perm(MODERATE_CLUB_PERMISSION)

    def get_fields(
        self, request: HttpRequest, obj: Report | None = None
    ) -> tuple[str, ...]:
        fields: tuple[str, ...] = ("club_code", "reason", "created_at", "closed_at")
        if self.has_moderate_permission(request):
            fields += ("reporter_player",)
        if request.user.has_perm("clubs.view_club"):
            fields += ("club_page",)
        return fields

    def get_readonly_fields(
        self, request: HttpRequest, obj: Report | None = None
    ) -> tuple[str, ...]:
        return self.get_fields(request, obj)

    @admin.display(description="Club", ordering="club__public_code")
    def club_code(self, report: Report) -> str:
        return report.club.public_code

    @admin.display(description="Club page")
    def club_page(self, report: Report) -> SafeString:
        return format_html(
            '<a href="{}">Open the club</a>',
            reverse(
                "admin:clubs_club_change",
                args=[report.club_id],
                current_app=self.admin_site.name,
            ),
        )

    @admin.display(boolean=True, description="Open")
    def is_open(self, report: Report) -> bool:
        return report.is_open

    @admin.display(description="Reporter's player")
    def reporter_player(self, report: Report) -> str:
        """The reporter's Player's OPEN Code, never the Account's email."""
        code = (
            Player.objects.filter(account_id=report.reporter_id)
            .values_list("public_code", flat=True)
            .first()
        )
        return code or "-"

    @audited_by_service
    @admin.action(permissions=["moderate"], description="Close selected reports")
    def close_selected(self, request: HttpRequest, queryset: QuerySet[Report]) -> None:
        reason = action_reason(request)
        problem = reason_problem(reason, BLANK_CLOSE_REASON)
        if problem is not None:
            self.message_user(request, problem, level=messages.WARNING)
            return
        count = 0
        for report in queryset.select_related("club").order_by("pk"):
            label = f"Report on {report.club.public_code}"
            try:
                if self.close_report(request, report, reason):
                    count += 1
                continue
            except NotAllowedToModerate:
                refused = "you may not close it."
            except self.model.DoesNotExist:
                # Removed with its Account after the action loaded it.
                refused = "it no longer exists."
            self.message_user(
                request, f"{label} was not closed: {refused}", level=messages.WARNING
            )
        if count:
            self.message_user(request, f"{count} report(s) closed.")


@admin.register(ClubReport)
class ClubReportAdmin(_ClubReportAdmin[ClubReport]):
    """Reports of Clubs to moderators (#888, ADR 0171)."""

    def close_report(
        self, request: HttpRequest, report: ClubReport, reason: str
    ) -> bool:
        return close_club_report(report, actor=request.user, reason=reason)


@admin.register(ClubPictureReport)
class ClubPictureReportAdmin(_ClubReportAdmin[ClubPictureReport]):
    """Reports of Clubs' pictures to moderators (#885, ADR 0172).

    With ``clubs.moderate_club``, a moderator sees the Club's current picture
    while the report is open, whatever version it named, so a replace never
    hides one from review. The actions remove it, remove it and block further
    uploads, or close the report without a removal.
    """

    actions = ("remove_selected", "remove_and_block_selected", "close_selected")

    def close_report(
        self, request: HttpRequest, report: ClubPictureReport, reason: str
    ) -> bool:
        return close_club_picture_report(report, actor=request.user, reason=reason)

    def get_fields(
        self, request: HttpRequest, obj: ClubPictureReport | None = None
    ) -> tuple[str, ...]:
        fields = super().get_fields(request, obj)
        if self.has_moderate_permission(request):
            fields += ("reported_picture",)
        return fields

    @admin.display(description="Reported picture")
    def reported_picture(self, report: ClubPictureReport) -> str:
        if not _shows_picture(report):
            return "Not shown: the report is closed or there is no picture."
        return format_html(
            '<img src="{}" width="256" height="256" alt="Reported picture">',
            reverse(
                "admin:clubs_clubpicturereport_picture",
                args=[report.pk],
                current_app=self.admin_site.name,
            ),
        )

    def get_urls(self) -> list[URLPattern]:
        picture = path(
            "<path:object_id>/picture/",
            self.admin_site.admin_view(self.picture_view),
            name="clubs_clubpicturereport_picture",
        )
        return [picture, *super().get_urls()]

    def picture_view(self, request: HttpRequest, object_id: str) -> HttpResponse:
        """The current picture of the Club an open report is on."""
        if request.method != "GET":
            return HttpResponseNotAllowed(["GET"])
        if not self.has_moderate_permission(request):
            raise PermissionDenied
        report = self.get_object(request, unquote(object_id))
        if report is None or not _shows_picture(report):
            raise Http404
        return review_response(report.club.picture_key)

    @audited_by_service
    @admin.action(permissions=["moderate"], description="Remove the reported pictures")
    def remove_selected(
        self, request: HttpRequest, queryset: QuerySet[ClubPictureReport]
    ) -> None:
        self._remove(request, queryset, block=False)

    @audited_by_service
    @admin.action(
        permissions=["moderate"],
        description="Remove the reported pictures and block further uploads",
    )
    def remove_and_block_selected(
        self, request: HttpRequest, queryset: QuerySet[ClubPictureReport]
    ) -> None:
        self._remove(request, queryset, block=True)

    def _remove(
        self,
        request: HttpRequest,
        queryset: QuerySet[ClubPictureReport],
        *,
        block: bool,
    ) -> None:
        closed = queryset.filter(closed_at__isnull=False).count()
        if closed:
            self.message_user(
                request,
                f"{closed} closed report(s) skipped: a closed report removes nothing.",
                level=messages.WARNING,
            )
        removed: set[int] = set()
        blocked_only: set[int] = set()
        open_reports = queryset.filter(closed_at__isnull=True)
        for report in open_reports.select_related("club").order_by("pk"):
            if report.club_id in removed | blocked_only:
                # The first report on the Club closed this one too.
                continue
            try:
                done = moderator_remove_club_picture(
                    report=report, moderator=request.user, block_uploads=block
                )
                (removed if done else blocked_only).add(report.club_id)
                continue
            except NotAllowedToModerate:
                refused = "you may not remove it."
            except ReportClosed:
                refused = "the report was closed meanwhile."
            except ClubPictureReport.DoesNotExist:
                refused = "the report no longer exists."
            except PictureChanged:
                refused = (
                    "the club has no picture now. Remove and block, or close the "
                    "report."
                )
            self.message_user(
                request,
                f"Report on {report.club.public_code}: the picture was not "
                f"removed: {refused}",
                level=messages.WARNING,
            )
        if removed:
            self.message_user(request, f"{len(removed)} picture(s) removed.")
        if blocked_only:
            self.message_user(
                request,
                f"{len(blocked_only)} club(s) with no picture now: uploads blocked "
                "and reports closed.",
            )


def _shows_picture(report: ClubPictureReport) -> bool:
    return report.is_open and bool(report.club.picture_key)


class OpenRequestFilter(admin.SimpleListFilter):
    """Open (not closed) or closed verification requests."""

    title = "open"
    parameter_name = "open"

    def lookups(self, request: HttpRequest, model_admin: Any) -> list[tuple[str, str]]:
        return [("yes", "Open"), ("no", "Closed")]

    def queryset(
        self, request: HttpRequest, queryset: QuerySet[OrganizerVerificationRequest]
    ) -> QuerySet[OrganizerVerificationRequest]:
        if self.value() == "yes":
            return queryset.filter(closed_at__isnull=True)
        if self.value() == "no":
            return queryset.filter(closed_at__isnull=False)
        return queryset


@admin.register(OrganizerVerificationRequest)
class OrganizerVerificationRequestAdmin(admin.ModelAdmin[OrganizerVerificationRequest]):
    """Requests that moderators verify an Organizer (#229). Read-only.

    Requests on an Organizer the viewer is a member of are left out of
    the list, the change page, and the close action (``get_queryset``),
    so no member reviews their own request. The requesting Account is
    not shown; it is only the create event's actor.
    """

    list_display = ("organizer_code", "created_at", "is_open")
    list_filter = (OpenRequestFilter,)
    list_select_related = ("organizer",)
    search_fields = ("organizer__public_code",)
    ordering = ("-created_at", "-pk")
    actions = ("close_selected", "ask_selected")
    action_form = ReasonActionForm
    fieldsets = (
        (
            None,
            {
                "fields": (
                    "request_number",
                    "organizer_code",
                    "website_display",
                    "event_links_display",
                    "events_per_month",
                    "matches_per_month",
                    "submission_method",
                    "platform_name",
                    "clubs_display",
                    "note",
                    "attests_honest_results",
                    "attests_void_and_unverify",
                    "statement",
                    "created_at",
                    "closed_at",
                    "accepted_evidence_level",
                )
            },
        ),
        (
            "Automated checks",
            {
                "fields": (
                    "domain_token",
                    "domain_check",
                    "domain_checked_at",
                    "listing_check",
                    "listings_checked_at",
                    "listing_results",
                )
            },
        ),
        ("Moderator checklist", {"fields": ("moderator_checklist",)}),
    )
    readonly_fields = tuple(
        str(name) for _, options in fieldsets for name in options["fields"]
    )

    def get_queryset(
        self, request: HttpRequest
    ) -> QuerySet[OrganizerVerificationRequest]:
        return (
            super()
            .get_queryset(request)
            .exclude(organizer_id__in=_member_organizer_ids(request))
        )

    def get_object(
        self, request: HttpRequest, object_id: str, from_field: str | None = None
    ) -> OrganizerVerificationRequest | None:
        found = super().get_object(request, object_id, from_field)
        if found is not None:
            setattr(found, _VIEWER_ATTRIBUTE, request.user)
        return found

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_change_permission(
        self, request: HttpRequest, obj: OrganizerVerificationRequest | None = None
    ) -> bool:
        return False

    def has_delete_permission(
        self, request: HttpRequest, obj: OrganizerVerificationRequest | None = None
    ) -> bool:
        return False

    def has_verify_permission(self, request: HttpRequest) -> bool:
        """Django shows an action marked ``permissions=["verify"]`` only
        when this is True.
        """
        return request.user.has_perm(VERIFY_PERMISSION)

    @admin.display(description="Request number")
    def request_number(self, request: OrganizerVerificationRequest) -> int:
        """The row id, which the Organizer verify action takes (#687)."""
        return request.pk

    @admin.display(description="Organizer", ordering="organizer__public_code")
    def organizer_code(self, request: OrganizerVerificationRequest) -> str:
        return request.organizer.public_code

    @admin.display(boolean=True, description="Open")
    def is_open(self, request: OrganizerVerificationRequest) -> bool:
        return request.is_open

    @admin.display(description="Website")
    def website_display(self, request: OrganizerVerificationRequest) -> str:
        """Escaped text, never a live link (Django renders a read-only URL
        field as one)."""
        return request.website or "-"

    @admin.display(description="Event listings")
    def event_links_display(self, request: OrganizerVerificationRequest) -> SafeString:
        """Each link as escaped text, one per line, never a live link."""
        links = request.event_links if isinstance(request.event_links, list) else []
        return format_html_join(
            "", "<div>{}</div>", ((str(link),) for link in links)
        ) or SafeString("-")

    @admin.display(description="Clubs")
    def clubs_display(self, request: OrganizerVerificationRequest) -> str:
        """The named Clubs by OPEN Code, as the request stores them."""
        return ", ".join(_club_codes(request)) or "-"

    @admin.display(description="Checklist")
    def moderator_checklist(self, request: OrganizerVerificationRequest) -> SafeString:
        """What the request gives, and the evidence level it meets now
        (``evidence_level_met``, the rule ``verify_organizer`` uses)."""
        granted = granted_club_codes(request)
        shared = shared_admin_codes(request)
        clubs = format_html_join(
            "",
            "<li>{}: {}; {}: {}</li>",
            (
                (
                    code,
                    "allowed this organizer"
                    if code in granted
                    else "has not allowed this organizer",
                    code,
                    # Information only: a grant the Organizer may have made
                    # itself. It changes no evidence level.
                    "shares an admin with this organizer"
                    if code in shared
                    else "shares no admin with this organizer",
                )
                for code in sorted(_club_codes(request))
            ),
        )
        attested = request.attests_honest_results and request.attests_void_and_unverify
        links = request.event_links if isinstance(request.event_links, list) else []
        if request.closed_at is not None:
            status = format_html("<li>{}</li>", "Status: Closed")
        else:
            level = evidence_level_met(request)
            status = format_html(
                "<li>Evidence level met now: {}</li>",
                level.label if level is not None else "Not enough to verify",
            )
        return format_html(
            "<ul><li>Event listings given: {}</li>"
            "<li>Named clubs:<ul>{}</ul></li>"
            "<li>Attestations: {}</li>"
            "<li>Domain check: {}{}</li>"
            "<li>Listing check: {}{}</li>{}"
            "<li>Submitting admin's verified address is on the website host: {}</li>"
            "{}{}{}{}</ul>",
            len(links),
            clubs or format_html("<li>{}</li>", "None"),
            "all given" if attested else "missing",
            request.get_domain_check_display(),
            _checked_at(request.domain_checked_at),
            request.get_listing_check_display(),
            _checked_at(request.listings_checked_at),
            _listing_results(request),
            # Information only: weaker evidence that never sets the
            # domain check, and never the address itself.
            address_on_website(request),
            _repeat_applicants(request),
            _withdrawals(request),
            _questions(request),
            status,
        )

    @audited_by_service
    @admin.action(permissions=["verify"], description="Close selected requests")
    def close_selected(
        self, request: HttpRequest, queryset: QuerySet[OrganizerVerificationRequest]
    ) -> None:
        reason = action_reason(request)
        problem = reason_problem(reason, BLANK_REQUEST_CLOSE_REASON)
        if problem is not None:
            self.message_user(request, problem, level=messages.WARNING)
            return
        count = 0
        for verification in queryset.select_related("organizer").order_by("pk"):
            # The OPEN Code only: the name may be a person's.
            label = f"Request on {verification.organizer.public_code}"
            try:
                if close_verification_request(
                    verification, actor=request.user, reason=reason
                ):
                    count += 1
            except NotAllowedToCloseRequest:
                self.message_user(
                    request,
                    f"{label} was not closed: you may not close it.",
                    level=messages.WARNING,
                )
        if count:
            self.message_user(request, f"{count} request(s) closed.")

    @audited_by_service
    @admin.action(
        permissions=["verify"], description="Ask the organizer for more information"
    )
    def ask_selected(
        self, request: HttpRequest, queryset: QuerySet[OrganizerVerificationRequest]
    ) -> None:
        """The typed reason is the question (#394). The Organizer's admins
        are emailed that one was asked, never its text."""
        note = action_reason(request)
        problem = reason_problem(note, BLANK_QUESTION)
        if problem is not None:
            self.message_user(request, problem, level=messages.WARNING)
            return
        count = 0
        for verification in queryset.select_related("organizer").order_by("pk"):
            # The OPEN Code only: the name may be a person's.
            label = f"Request on {verification.organizer.public_code}"
            try:
                ask_question(verification, actor=request.user, note=note)
            except NotAllowedToAsk:
                self.message_user(
                    request,
                    f"{label} was not asked: you may not ask it.",
                    level=messages.WARNING,
                )
                continue
            except QuestionRefused as refused:
                # Fixed text, never the note.
                self.message_user(
                    request,
                    f"{label} was not asked: {refused}",
                    level=messages.WARNING,
                )
                continue
            count += 1
        if count:
            self.message_user(request, f"{count} question(s) asked.")


class OpenRereviewFilter(admin.SimpleListFilter):
    """Open (not closed) or closed re-reviews."""

    title = "open"
    parameter_name = "open"

    def lookups(self, request: HttpRequest, model_admin: Any) -> list[tuple[str, str]]:
        return [("yes", "Open"), ("no", "Closed")]

    def queryset(
        self, request: HttpRequest, queryset: QuerySet[OrganizerRereview]
    ) -> QuerySet[OrganizerRereview]:
        if self.value() == "yes":
            return queryset.filter(closed_at__isnull=True)
        if self.value() == "no":
            return queryset.filter(closed_at__isnull=False)
        return queryset


@admin.register(OrganizerRereview)
class OrganizerRereviewAdmin(admin.ModelAdmin[OrganizerRereview]):
    """Verified Organizers back in review (#394). Read-only.

    Re-reviews on an Organizer the viewer is a member of are left out of
    the list, the change page, and the clear action (``get_queryset``).
    A moderator clears one with the clear action and a typed reason
    (``apps.clubs.rereviews.clear_rereview``), or unverifies the
    Organizer from its page. A re-review changes nothing on its own.
    """

    list_display = ("organizer_code", "trigger", "flag_count", "opened_at", "is_open")
    list_filter = (OpenRereviewFilter, "trigger")
    list_select_related = ("organizer",)
    search_fields = ("organizer__public_code",)
    ordering = ("-opened_at", "-pk")
    actions = ("clear_selected",)
    action_form = ReasonActionForm
    fields = (
        "organizer_code",
        "trigger",
        "flag_count",
        "opened_at",
        "closed_at",
        "close_rule",
    )
    readonly_fields = fields

    def get_queryset(self, request: HttpRequest) -> QuerySet[OrganizerRereview]:
        return (
            super()
            .get_queryset(request)
            .exclude(organizer_id__in=_member_organizer_ids(request))
        )

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_change_permission(
        self, request: HttpRequest, obj: OrganizerRereview | None = None
    ) -> bool:
        return False

    def has_delete_permission(
        self, request: HttpRequest, obj: OrganizerRereview | None = None
    ) -> bool:
        return False

    def has_verify_permission(self, request: HttpRequest) -> bool:
        """Django shows an action marked ``permissions=["verify"]`` only
        when this is True.
        """
        return request.user.has_perm(VERIFY_PERMISSION)

    @admin.display(description="Organizer", ordering="organizer__public_code")
    def organizer_code(self, rereview: OrganizerRereview) -> SafeString:
        """The Organizer's OPEN Code, linked to its page, never its name."""
        return format_html(
            '<a href="{}">{}</a>',
            reverse(
                "admin:clubs_organizer_change",
                args=[rereview.organizer_id],
                current_app=self.admin_site.name,
            ),
            rereview.organizer.public_code,
        )

    @admin.display(boolean=True, description="Open")
    def is_open(self, rereview: OrganizerRereview) -> bool:
        return rereview.is_open

    @audited_by_service
    @admin.action(permissions=["verify"], description="Clear selected re-reviews")
    def clear_selected(
        self, request: HttpRequest, queryset: QuerySet[OrganizerRereview]
    ) -> None:
        reason = action_reason(request)
        problem = reason_problem(reason, BLANK_CLEAR_REASON)
        if problem is not None:
            self.message_user(request, problem, level=messages.WARNING)
            return
        count = 0
        for rereview in queryset.select_related("organizer").order_by("pk"):
            # The OPEN Code only: the name may be a person's.
            label = f"Re-review of {rereview.organizer.public_code}"
            try:
                if clear_rereview(rereview, actor=request.user, reason=reason):
                    count += 1
            except NotAllowedToClearRereview:
                self.message_user(
                    request,
                    f"{label} was not cleared: you may not clear it.",
                    level=messages.WARNING,
                )
        if count:
            self.message_user(request, f"{count} re-review(s) cleared.")
