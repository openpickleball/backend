"""The moderator's match admin (#40, #273).

Matches are read-only here: nothing is added, changed, or deleted through
a form, and moderators do not review single matches (#273, ADR 0034).
The list shows every match by default; the "Disputed or held" filter
narrows it to disputed matches and ones an open flag links to a match
that is not voided. Signal flags (``SIGNAL_FLAG_REASONS``, such as the
unusual submission flags, #206) hold nothing and are not shown at all:
moderators see them only as counts, in the Organizer review (ADR 0049),
in an app review (#560, ADR 0128), and as daily totals of OPEN on the
Matches tab of the Operations pages (#813).
Moderators
(``apps.matches.permissions.is_moderator``) get two actions, each through
``apps.matches.workflow``:

- void upload batch: for one selected match, voids every match of its
  Submission Batch (``start_submission_batch_void``, then the task).
- void submitter since: for one selected match, voids every match its
  submitter recorded on or after the day (UTC) the selected match was
  recorded (``start_submitter_void``, then the task).

- release upload batch: for one selected trial match (#371, ADR 0064),
  confirms every pending trial match of its Submission Batch
  (``release_submission_batch``).
- release Organizer since: for one selected trial match, confirms every
  pending trial match on its Organizer's Events recorded on or after the
  day (UTC) the selected match was recorded
  (``release_organizer_matches``).
- release application since: for one selected direct trial match (#557,
  ADR 0128), confirms every pending direct trial match its application
  recorded on or after the day (UTC) the selected match was recorded
  (``release_application_matches``).

Each first shows a confirmation page with how many matches the run would
change, and changes nothing until the moderator confirms. A confirmed bulk
void is stored as a ``BulkVoidRun`` and runs in the background
(``apps.matches.tasks.run_bulk_void``, #542, ADR 0125); the match's detail
page lists the runs for its batch and its submitter, with their counts. Each needs a typed reason (``ReasonActionForm``),
which goes into its Audit Events. A match whose correction chain holds
the moderator's own Player is counted as refused, and so is, for a void,
a match an open flag links to such a match (#326), and, for a release, a
match of an Organizer the moderator is a member of or of an application
they own, every match of one with no direct authority, a match whose Club
no longer grants its application (#556), and an application's correction
or repeat that waits for its players only (#558). Pages and
messages show matches and players by OPEN Code, and an application by its
``client_id``, only, never a name or an email.
"""

from datetime import UTC
from typing import Any

from django.contrib import admin, messages
from django.db.models import Exists, OuterRef, Prefetch, Q, QuerySet
from django.http import HttpRequest, HttpResponse
from django.template.response import TemplateResponse

from apps.audit.admin_actions import (
    ReasonActionForm,
    action_reason,
    reason_problem,
)
from apps.audit.admin_audit import audited_by_service
from apps.matches.models import (
    SIGNAL_FLAG_REASONS,
    BulkVoidRun,
    BulkVoidScope,
    FlagReason,
    Match,
    MatchFlag,
    MatchStatus,
    SubmissionBatch,
    Team,
    holding_flag_q,
)
from apps.matches.permissions import MatchActionDenied, is_moderator
from apps.matches.tasks import queue_bulk_void
from apps.matches.workflow import (
    BulkReleaseResult,
    release_application_matches,
    release_organizer_matches,
    release_submission_batch,
    start_submission_batch_void,
    start_submitter_void,
    submission_batch_matches,
    submitter_matches,
    trial_application_matches,
    trial_batch_matches,
    trial_organizer_matches,
)

BLANK_REASON = "Give a reason for this action."
BULK_SELECT_ONE = "Select exactly one match to void in bulk."
NO_BATCH = "The selected match did not come in an upload batch."
BULK_CONFIRMATION = "admin/matches/match/bulk_void_confirmation.html"
RELEASE_SELECT_ONE = "Select exactly one trial match to release in bulk."
NOT_TRIAL = "The selected match is not a trial match."
NOT_ORGANIZER_TRIAL = "The selected match is not an organizer's trial match."
NOT_APPLICATION_TRIAL = "The selected match is not an application's trial match."
RELEASE_CONFIRMATION = "admin/matches/match/bulk_release_confirmation.html"

# Open flags that hold a match. Signal flags (SIGNAL_FLAG_REASONS, #206)
# hold nothing and are never shown here: moderators see them only as
# counts, in the Organizer review (ADR 0049), in an app review (#560), and as
# daily totals of OPEN on the Operations pages (#813).
_OPEN_FLAGS = MatchFlag.objects.filter(resolved_at__isnull=True).exclude(
    reason__in=SIGNAL_FLAG_REASONS
)


def _open_flags_on() -> QuerySet[MatchFlag]:
    """Open flags that hold their ``match`` (``holding_flag_q``)."""
    return _OPEN_FLAGS.filter(holding_flag_q("match", "duplicate_of"))


def _open_flags_naming() -> QuerySet[MatchFlag]:
    """Open flags that hold their ``duplicate_of`` (``holding_flag_q``)."""
    return _OPEN_FLAGS.filter(holding_flag_q("duplicate_of", "match"))


def disputed_or_held(queryset: QuerySet[Match]) -> QuerySet[Match]:
    """Matches that are not voided and are disputed or held by an open flag."""
    held = Exists(_open_flags_on().filter(match=OuterRef("pk"))) | Exists(
        _open_flags_naming().filter(duplicate_of=OuterRef("pk"))
    )
    return queryset.exclude(status=MatchStatus.VOIDED).filter(
        Q(status=MatchStatus.DISPUTED) | held
    )


class DisputedOrHeldFilter(admin.SimpleListFilter):
    """Every match by default; "Disputed or held" narrows the list."""

    title = "disputed or held"
    parameter_name = "held"

    def lookups(
        self, request: HttpRequest, model_admin: admin.ModelAdmin[Any]
    ) -> list[tuple[str, str]]:
        return [("yes", "Disputed or held")]

    def queryset(self, request: HttpRequest, queryset: QuerySet[Any]) -> QuerySet[Any]:
        if self.value() == "yes":
            return disputed_or_held(queryset)
        return queryset


class _FlagInline(admin.TabularInline[MatchFlag, Match]):
    model = MatchFlag
    extra = 0
    can_delete = False

    def get_queryset(self, request: HttpRequest) -> QuerySet[MatchFlag]:
        # Signal flags are shown only as counts, in the Organizer review
        # (#206), in an app review (#560), and as daily totals of OPEN on the
        # Operations pages (#813).
        return super().get_queryset(request).exclude(reason__in=SIGNAL_FLAG_REASONS)

    def has_add_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False

    def has_change_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False

    def has_delete_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False


class FlagsOnMatchInline(_FlagInline):
    fk_name = "match"
    fields = ("reason", "duplicate_of", "created_at", "resolution", "resolved_at")
    readonly_fields = fields
    verbose_name = "flag on this match"
    verbose_name_plural = "flags on this match"


class FlagsNamingMatchInline(_FlagInline):
    fk_name = "duplicate_of"
    fields = ("reason", "match", "created_at", "resolution", "resolved_at")
    readonly_fields = fields
    verbose_name = "flag naming this match"
    verbose_name_plural = "flags naming this match as the earlier one"


@admin.register(Match)
class MatchAdmin(admin.ModelAdmin[Match]):
    """Read-only matches, with the moderator's bulk void actions."""

    list_display = (
        "public_code",
        "status",
        "organizer_trial",
        "application_trial",
        "played_on",
        "format",
        "review",
    )
    list_filter = (
        DisputedOrHeldFilter,
        "status",
        "organizer_trial",
        "application_trial",
    )
    search_fields = ("public_code",)
    ordering = ("-played_on", "-pk")
    fields = (
        "public_code",
        "status",
        "organizer_trial",
        "application_trial",
        "review",
        "format",
        "rating_format",
        "match_type",
        "played_on",
        "played_at",
        "played_at_utc_offset",
        "best_of",
        "game_target",
        "win_by",
        "score_cap",
        "scoring_type",
        "teams",
        "scores",
        "submitted_by",
        "event",
        "club",
        "corrects",
        "location",
        "event_label",
        "bracket_label",
        "sequence",
        "submission_batch",
        "created_at",
        "bulk_void_runs",
    )
    readonly_fields = fields
    inlines = (FlagsOnMatchInline, FlagsNamingMatchInline)
    actions = (
        "void_batch_selected",
        "void_submitter_selected",
        "release_batch_selected",
        "release_organizer_selected",
        "release_application_selected",
    )
    action_form = ReasonActionForm

    def get_queryset(self, request: HttpRequest) -> QuerySet[Match]:
        return (
            super()
            .get_queryset(request)
            .prefetch_related(
                Prefetch("flags", queryset=_open_flags_on(), to_attr="open_flags"),
                Prefetch(
                    "duplicate_flags",
                    queryset=_open_flags_naming(),
                    to_attr="open_flags_naming",
                ),
            )
        )

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_change_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False

    def has_delete_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False

    def has_moderate_permission(self, request: HttpRequest) -> bool:
        """Django shows an action marked ``permissions=["moderate"]`` only
        when this is True.
        """
        return is_moderator(request.user)

    # Computed fields

    @admin.display(description="Disputed or held")
    def review(self, match: Match) -> str:
        parts: list[str] = []
        if match.status == MatchStatus.DISPUTED:
            parts.append("Disputed")
        flags = [
            *getattr(match, "open_flags", []),
            *getattr(match, "open_flags_naming", []),
        ]
        reasons = sorted({FlagReason(flag.reason).label for flag in flags})
        parts.extend(str(reason) for reason in reasons)
        return "; ".join(parts) or "-"

    @admin.display(description="Teams")
    def teams(self, match: Match) -> str:
        participants = match.participants.select_related("player").order_by(
            "team", "pk"
        )
        codes: dict[str, list[str]] = {Team.A: [], Team.B: []}
        for participant in participants:
            codes[participant.team].append(participant.player.public_code)
        return f"A: {', '.join(codes[Team.A])}; B: {', '.join(codes[Team.B])}"

    @admin.display(description="Scores")
    def scores(self, match: Match) -> str:
        games = match.games.order_by("game_number")
        return ", ".join(f"{g.team_a_score}-{g.team_b_score}" for g in games) or "-"

    @admin.display(description="Submitted by")
    def submitted_by(self, match: Match) -> str:
        # Never the Account itself: its __str__ is the email.
        if match.submitted_by_user_id is not None:
            return "Account"
        application = match.submitted_by_application
        return application.client_id if application is not None else "-"

    # Actions

    # The bulk void services record their own events, and must never run
    # inside an outer transaction (#101).
    @audited_by_service
    @admin.action(
        permissions=["moderate"],
        description="Void every match in the selected match's upload batch",
    )
    def void_batch_selected(
        self, request: HttpRequest, queryset: QuerySet[Match]
    ) -> HttpResponse | None:
        return self._bulk(request, queryset, "batch")

    @audited_by_service
    @admin.action(
        permissions=["moderate"],
        description=(
            "Void every match its submitter recorded on or after the selected "
            "match's day (UTC)"
        ),
    )
    def void_submitter_selected(
        self, request: HttpRequest, queryset: QuerySet[Match]
    ) -> HttpResponse | None:
        return self._bulk(request, queryset, "submitter")

    def _bulk(
        self, request: HttpRequest, queryset: QuerySet[Match], scope: str
    ) -> HttpResponse | None:
        """Show the bulk void confirmation page, or run it on ``post=yes``.

        Both POSTs check the reason and the single selection again. The
        page shows the selected match's OPEN Code, the scope (the batch,
        or the submitter as "Account" or its application's ``client_id``,
        with the date), the counts, and the reason, never a name or email.
        """
        reason = action_reason(request)
        problem = reason_problem(reason, BLANK_REASON)
        if problem is not None:
            self.message_user(request, problem, level=messages.WARNING)
            return None
        pks = list(queryset.order_by("pk").values_list("pk", flat=True)[:2])
        if len(pks) != 1:
            self.message_user(request, BULK_SELECT_ONE, level=messages.WARNING)
            return None
        match = Match.objects.select_related(
            "submission_batch", "submitted_by_user", "submitted_by_application"
        ).get(pk=pks[0])
        batch: SubmissionBatch | None = match.submission_batch
        recorded_since = match.created_at.astimezone(UTC).date()
        if scope == "batch":
            if batch is None:
                self.message_user(request, NO_BATCH, level=messages.WARNING)
                return None
            matches = submission_batch_matches(batch)
        else:
            submitter = match.submitted_by_user or match.submitted_by_application
            assert submitter is not None  # noqa: S101 - for mypy: one submitter, a database rule
            matches = submitter_matches(submitter, recorded_since)
        if request.POST.get("post") != "yes":
            context = {
                **self.admin_site.each_context(request),
                "title": "Void matches in bulk",
                "opts": self.opts,
                "match": match,
                "scope": scope,
                "batch": batch,
                "submitter": self.submitted_by(match),
                "recorded_since": recorded_since.isoformat(),
                "to_void": matches.exclude(status=MatchStatus.VOIDED).count(),
                "already_voided": matches.filter(status=MatchStatus.VOIDED).count(),
                "reason": reason,
                "action": request.POST.get("action", ""),
                "selected": match.pk,
            }
            return TemplateResponse(request, BULK_CONFIRMATION, context)
        try:
            run = self._start_bulk(request, match, scope, reason)
        except MatchActionDenied:
            self.message_user(
                request, MatchActionDenied.message, level=messages.WARNING
            )
            return None
        queue_bulk_void(run)
        self.message_user(
            request,
            f"{run} is queued and runs in the background. Its progress and "
            f'result show under "Bulk void runs" on match {match.public_code}\'s '
            "page.",
        )
        return None

    @staticmethod
    def _start_bulk(
        request: HttpRequest, match: Match, scope: str, reason: str
    ) -> BulkVoidRun:
        """Check the bulk void and store its run, which a task then runs
        (#542, ADR 0125)."""
        if scope == "batch":
            assert match.submission_batch is not None  # noqa: S101 - for mypy: _bulk refused a match with no batch
            return start_submission_batch_void(
                match.submission_batch, actor=request.user, reason=reason
            )
        submitter = match.submitted_by_user or match.submitted_by_application
        assert submitter is not None  # noqa: S101 - for mypy: matches_match_one_submitter
        return start_submitter_void(
            submitter,
            recorded_since=match.created_at.astimezone(UTC).date(),
            actor=request.user,
            reason=reason,
        )

    @admin.display(description="Bulk void runs")
    def bulk_void_runs(self, match: Match) -> str:
        """The bulk void runs whose scope names this match's batch or its
        submitter, newest first, with their state and counts (#542). Row
        ids, dates, and counts only, never a name, an email, or a reason.
        The run of a revoked application (#559) has no date, and its
        skipped matches are the trial matches it left alone, most of them
        confirmed, not only voided ones. A run the Event's Organizer
        started for its own upload (#761) is named apart from a
        moderator's.
        """
        reach = Q(pk__in=[])
        if match.submission_batch_id is not None:
            reach |= Q(submission_batch_id=match.submission_batch_id)
        if match.submitted_by_user_id is not None:
            reach |= Q(submitted_by_user_id=match.submitted_by_user_id)
        if match.submitted_by_application_id is not None:
            reach |= Q(submitted_by_application_id=match.submitted_by_application_id)
        runs = BulkVoidRun.objects.filter(reach).order_by("-pk")[:20]
        lines = []
        for run in runs:
            skipped = "already voided"
            if run.scope == BulkVoidScope.BATCH:
                what = "upload batch"
            elif run.scope == BulkVoidScope.ORGANIZER:
                what = "upload voided by its organizer"
            elif run.scope == BulkVoidScope.REVOCATION:
                what = "application revoked"
                skipped = "left alone"
            else:
                assert run.recorded_since is not None  # noqa: S101 - for mypy: matches_bulkvoidrun_scope_fits_target
                what = f"submitter since {run.recorded_since.isoformat()} (UTC)"
            state = (
                f"finished {run.finished_at:%Y-%m-%d %H:%M} UTC"
                if run.finished_at is not None
                else "queued or running"
            )
            lines.append(
                f"{run}, {what}, {state}: {run.voided} voided, "
                f"{run.skipped} {skipped}, {run.refused} refused"
            )
        return "; ".join(lines) or "-"

    # The bulk release services record their own events, and must never
    # run inside an outer transaction (#371).
    @audited_by_service
    @admin.action(
        permissions=["moderate"],
        description="Release every pending trial match in the selected match's upload batch",
    )
    def release_batch_selected(
        self, request: HttpRequest, queryset: QuerySet[Match]
    ) -> HttpResponse | None:
        return self._release(request, queryset, "batch")

    @audited_by_service
    @admin.action(
        permissions=["moderate"],
        description=(
            "Release every pending trial match of the selected match's organizer "
            "recorded on or after its day (UTC)"
        ),
    )
    def release_organizer_selected(
        self, request: HttpRequest, queryset: QuerySet[Match]
    ) -> HttpResponse | None:
        return self._release(request, queryset, "organizer")

    @audited_by_service
    @admin.action(
        permissions=["moderate"],
        description=(
            "Release every pending trial match of the selected match's application "
            "recorded on or after its day (UTC)"
        ),
    )
    def release_application_selected(
        self, request: HttpRequest, queryset: QuerySet[Match]
    ) -> HttpResponse | None:
        return self._release(request, queryset, "application")

    def _release(
        self, request: HttpRequest, queryset: QuerySet[Match], scope: str
    ) -> HttpResponse | None:
        """Show the bulk release confirmation page, or run it on ``post=yes``.

        As ``_bulk``: both POSTs check the reason and the single selection
        again, the selected match must be a trial match of the action's
        kind, and the page shows OPEN Codes, a ``client_id``, and counts
        only, never a name or an email.
        """
        reason = action_reason(request)
        problem = reason_problem(reason, BLANK_REASON)
        if problem is not None:
            self.message_user(request, problem, level=messages.WARNING)
            return None
        pks = list(queryset.order_by("pk").values_list("pk", flat=True)[:2])
        if len(pks) != 1:
            self.message_user(request, RELEASE_SELECT_ONE, level=messages.WARNING)
            return None
        match = Match.objects.select_related(
            "submission_batch", "event__organizer", "submitted_by_application"
        ).get(pk=pks[0])
        problem = self._release_problem(match, scope)
        if problem is not None:
            self.message_user(request, problem, level=messages.WARNING)
            return None
        batch: SubmissionBatch | None = match.submission_batch
        organizer = match.event.organizer if match.event is not None else None
        application = match.submitted_by_application
        recorded_since = match.created_at.astimezone(UTC).date()
        if scope == "batch":
            assert batch is not None  # noqa: S101 - for mypy: _release_problem refused none
            matches = trial_batch_matches(batch)
        elif scope == "organizer":
            assert organizer is not None  # noqa: S101 - for mypy: matches_match_organizer_trial_needs_event
            matches = trial_organizer_matches(organizer, recorded_since)
        else:
            assert application is not None  # noqa: S101 - for mypy: matches_match_application_trial_is_direct
            matches = trial_application_matches(application, recorded_since)
        if request.POST.get("post") != "yes":
            context = {
                **self.admin_site.each_context(request),
                "title": "Release trial matches in bulk",
                "opts": self.opts,
                "match": match,
                "scope": scope,
                "batch": batch,
                "organizer": organizer.public_code if organizer else None,
                "application": application.client_id if application else None,
                "recorded_since": recorded_since.isoformat(),
                "to_release": matches.filter(status=MatchStatus.PENDING).count(),
                "not_pending": matches.exclude(status=MatchStatus.PENDING).count(),
                "reason": reason,
                "action": request.POST.get("action", ""),
                "selected": match.pk,
            }
            return TemplateResponse(request, RELEASE_CONFIRMATION, context)
        try:
            result = self._run_release(request, match, scope, reason)
        except MatchActionDenied:
            self.message_user(
                request, MatchActionDenied.message, level=messages.WARNING
            )
            return None
        self.message_user(
            request,
            f"{result.released} match(es) released, {result.skipped} not pending, "
            f"{result.refused} refused.",
        )
        return None

    @staticmethod
    def _release_problem(match: Match, scope: str) -> str | None:
        """Why the action of ``scope`` cannot start from ``match``, as
        fixed text, or None."""
        if not (match.organizer_trial or match.application_trial):
            return NOT_TRIAL
        if scope == "batch" and match.submission_batch_id is None:
            return NO_BATCH
        if scope == "organizer" and not match.organizer_trial:
            return NOT_ORGANIZER_TRIAL
        if scope == "application" and not match.application_trial:
            return NOT_APPLICATION_TRIAL
        return None

    @staticmethod
    def _run_release(
        request: HttpRequest, match: Match, scope: str, reason: str
    ) -> BulkReleaseResult:
        if scope == "batch":
            assert match.submission_batch is not None  # noqa: S101 - for mypy: _release_problem refused none
            return release_submission_batch(
                match.submission_batch, actor=request.user, reason=reason
            )
        recorded_since = match.created_at.astimezone(UTC).date()
        if scope == "organizer":
            assert match.event is not None  # noqa: S101 - for mypy: matches_match_organizer_trial_needs_event
            return release_organizer_matches(
                match.event.organizer,
                recorded_since=recorded_since,
                actor=request.user,
                reason=reason,
            )
        assert match.submitted_by_application is not None  # noqa: S101 - for mypy: matches_match_application_trial_is_direct
        return release_application_matches(
            match.submitted_by_application,
            recorded_since=recorded_since,
            actor=request.user,
            reason=reason,
        )
