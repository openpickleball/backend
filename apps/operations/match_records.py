"""What OPEN counts about matches, uploads, and disputes (#813, ADR 0165).

``apps.operations.collectors`` stores the numbers, and the Matches tab shows
them (``match_health.py``). Only counts and times are read here, never who sent
or played a match, a typed reason, or what a results file holds (OD3).

Its models load inside the functions, because ``collectors.py`` reads the labels
in every process. The labels are written out for the same reason. A test
compares each with its enum.
"""

from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any, Final

from django.db.models import (
    Case,
    CharField,
    Count,
    Exists,
    F,
    Func,
    IntegerField,
    Min,
    OuterRef,
    Q,
    QuerySet,
    Subquery,
    Sum,
    Value,
    When,
)
from django.db.models.functions import Concat, Greatest

from apps.operations.thresholds import BULK_VOID_LATE_AFTER
from config import response_times

if TYPE_CHECKING:
    from apps.matches.models import Match

# Who sent a match in. The first that fits, from the end.
SOURCES: Final = ("player", "organizer", "results_file", "partner_app")
FORMATS: Final = ("singles", "doubles")
KINDS: Final = tuple(f"{source}.{name}" for source in SOURCES for name in FORMATS)

DISPUTED: Final = "disputed"
OTHER_STATES: Final = ("pending", "confirmed", "voided")

# The ranges of the time to confirm, in milliseconds: 1, 4, and 12 hours, then 1,
# 2, 3, 5, 7, 14, and 30 days. The labels are stored, so other ranges need a new
# metric.
CONFIRM_BOUNDS: Final = tuple(
    3_600_000 * hours for hours in (1, 4, 12, 24, 48, 72, 120, 168, 336, 720)
)
CONFIRM_LABELS: Final = response_times.labels(CONFIRM_BOUNDS)

FLAG_RULES: Final = (
    *("first_matches", "large_batch", "daily_volume"),
    *("player_daily_matches", "same_scores"),
)

FILE_ENDS: Final = ("received", "processed", "failed")
OTHER_ERROR: Final = "other"
FILE_ERRORS: Final = (
    *("not_utf8", "malformed", "bad_header", "no_rows", "too_many_rows"),
    *("expired", "voided", OTHER_ERROR),
)
ROW_RESULTS: Final = ("recorded", "duplicate", "failed")

# Bulk voids that are not finished: late after ``BULK_VOID_LATE_AFTER``.
OPEN_RUNS: Final = ("running", "late")


@dataclass(frozen=True, slots=True)
class Open:
    """How many cases are open, and when the oldest began. None when there is
    none, or when no row tells."""

    count: int
    oldest: datetime | None


@dataclass(frozen=True, slots=True)
class FilesOfADay:
    ends: Mapping[str, int]
    errors: Mapping[str, int]
    rows: Mapping[str, int]
    # How many seconds each processed file took.
    times: list[float]


def _within(field: str, start: datetime, end: datetime) -> Q:
    return Q(**{f"{field}__gte": start, f"{field}__lt": end})


# Matches


def recorded(start: datetime, end: datetime) -> "QuerySet[Match]":
    """The matches recorded from ``start`` until ``end``, in any state now.

    Not a correction, or a match that restores a void: OPEN had that match
    already. Every state is named, so that the index on the state and the time
    serves this.
    """
    from apps.matches.models import Match, MatchStatus

    return Match.objects.filter(
        _within("created_at", start, end),
        status__in=MatchStatus.values,
        corrects__isnull=True,
    )


def _by_kind(matches: "QuerySet[Match]") -> dict[str, int]:
    """How many there are of each source and format."""
    source = Case(
        When(submitted_by_application__isnull=False, then=Value("partner_app")),
        When(submission_batch__results_file__isnull=False, then=Value("results_file")),
        When(event__isnull=False, then=Value("organizer")),
        default=Value("player"),
        output_field=CharField(),
    )
    return dict(
        matches.order_by()
        .annotate(kind=Concat(source, Value("."), F("format")))
        .values_list("kind")
        .annotate(count=Count("*"))
    )


def recorded_by_kind(start: datetime, end: datetime) -> dict[str, int]:
    return _by_kind(recorded(start, end))


def counted_by_kind() -> dict[str, int]:
    """The matches that count toward ratings, corrections included."""
    from apps.matches.models import Match

    return _by_kind(Match.objects.counted())


def matches_by_state() -> dict[str, int]:
    from apps.matches.models import Match

    counts = Match.objects.order_by().values_list("status").annotate(count=Count("*"))
    return dict(counts)


def confirm_times(start: datetime, end: datetime) -> list[float]:
    """For each match that a player on each team had confirmed for the first time
    from ``start`` until ``end``, the seconds since it was recorded.

    Only matches that wait for their players: the reports of players, and trial
    matches. The confirmation rows tell it, because an Audit Event is read by its
    action and time only (OD7).
    """
    from apps.matches.models import (
        ConfirmationDecision,
        Match,
        MatchConfirmation,
        MatchType,
        Team,
    )

    confirmations = MatchConfirmation.objects.order_by().filter(
        decision=ConfirmationDecision.CONFIRM
    )

    def first_of(team: Team) -> Subquery:
        rows = confirmations.filter(
            match=OuterRef("pk"),
            player__match_participations__match=OuterRef("pk"),
            player__match_participations__team=team,
        )
        return Subquery(rows.order_by("created_at").values("created_at")[:1])

    found = (
        Match.objects.filter(
            Q(match_type=MatchType.SELF_REPORTED)
            | Q(organizer_trial=True)
            | Q(application_trial=True),
            pk__in=confirmations.filter(_within("created_at", start, end)).values(
                "match"
            ),
        )
        .annotate(first_a=first_of(Team.A), first_b=first_of(Team.B))
        # Greatest() would leave out one that is missing.
        .filter(first_a__isnull=False, first_b__isnull=False)
        .annotate(confirmed_at=Greatest("first_a", "first_b"))
        .filter(_within("confirmed_at", start, end))
        .values_list("created_at", "confirmed_at")
    )
    return [_seconds(recorded_at, at) for recorded_at, at in found]


def _seconds(start: datetime, end: datetime) -> float:
    return max(0.0, (end - start).total_seconds())


def unusual_flags(start: datetime, end: datetime) -> dict[str, int]:
    """The flags of each rule. A hold has no rule and is not in it."""
    from apps.matches.models import FlagReason, MatchFlag

    counts = (
        MatchFlag.objects.order_by()
        .filter(_within("created_at", start, end), reason=FlagReason.UNUSUAL_SUBMISSION)
        .values_list("rule")
        .annotate(count=Count("*"))
    )
    return dict(counts)


# What waits for somebody


def oldest_dispute() -> datetime | None:
    """The first dispute, that its player did not withdraw, of a match that is
    disputed now. A match that was settled and then disputed again can look
    older than its dispute is."""
    from apps.matches.models import (
        ConfirmationDecision,
        MatchConfirmation,
        MatchStatus,
    )

    withdrawn = MatchConfirmation.objects.filter(
        match=OuterRef("match"),
        player=OuterRef("player"),
        decision=ConfirmationDecision.WITHDRAW,
    )
    found = MatchConfirmation.objects.filter(
        ~Exists(withdrawn),
        decision=ConfirmationDecision.DISPUTE,
        match__status=MatchStatus.DISPUTED,
    ).aggregate(oldest=Min("created_at"))
    oldest: datetime | None = found["oldest"]
    return oldest


def held() -> Open:
    """The matches that an open flag keeps from counting, by the hold rule
    itself (``holding_flag_q``). ``workflow.held_condition`` asks the same for
    each match, which takes longer. A test compares the two."""
    from apps.matches.models import MatchStatus, holding_flag_q, open_duplicate_flags

    def holding(side: str, other: str) -> QuerySet[Any]:
        return (
            open_duplicate_flags()
            .order_by()
            .filter(holding_flag_q(side, other))
            .exclude(**{f"{side}__status": MatchStatus.VOIDED})
        )

    sides = {
        "match": holding("match", "duplicate_of"),
        "duplicate_of": holding("duplicate_of", "match"),
    }
    # A union has each match once.
    one, two = (flags.values_list(f"{side}_id") for side, flags in sides.items())
    since = (
        flags.aggregate(oldest=Min("created_at"))["oldest"] for flags in sides.values()
    )
    return Open(
        one.union(two).count(),
        min((at for at in since if at is not None), default=None),
    )


def void_disputes() -> Open:
    """The voided matches with an open dispute of the void, each once."""
    from apps.matches.models import VoidDispute

    found = VoidDispute.objects.filter(outcome="").aggregate(
        count=Count("match", distinct=True), oldest=Min("created_at")
    )
    return Open(found["count"], found["oldest"])


# Results files


def _rows_with(result: str) -> Func:
    """How many rows of the stored report have this result. The database counts
    them, so no report leaves it."""
    rows = Func(
        F("report"),
        template=f"""jsonb_path_query_array(%(expressions)s,
            '$[*] ? (@.result == "{result}")')""",
    )
    return Func(rows, function="jsonb_array_length", output_field=IntegerField())


def results_files(start: datetime, end: datetime) -> FilesOfADay:
    """The files that came in from ``start`` until ``end``, and what became of
    those whose processing ended then."""
    from apps.matches.models import ResultsFile, ResultsFileStatus

    files = ResultsFile.objects.order_by()
    ended = files.filter(_within("processed_at", start, end))
    done = ended.filter(status=ResultsFileStatus.DONE)
    failed = ended.filter(status=ResultsFileStatus.FAILED)
    errors: Counter[str] = Counter()
    for code, count in failed.values_list("error_code").annotate(count=Count("*")):
        errors[code if code in FILE_ERRORS else OTHER_ERROR] += count
    times = [
        _seconds(received_at, at)
        for received_at, at in done.values_list("created_at", "processed_at")
        # Never empty here: the time is in the range.
        if at is not None
    ]
    rows = ended.aggregate(**{name: Sum(_rows_with(name)) for name in ROW_RESULTS})
    received = files.filter(_within("created_at", start, end)).count()
    return FilesOfADay(
        ends=dict(zip(FILE_ENDS, (received, len(times), errors.total()), strict=True)),
        errors=errors,
        rows={name: count or 0 for name, count in rows.items()},
        times=times,
    )


# Bulk voids


def bulk_voids_finished(start: datetime, end: datetime) -> int:
    from apps.matches.models import BulkVoidRun

    return BulkVoidRun.objects.filter(_within("finished_at", start, end)).count()


def open_bulk_voids(now: datetime) -> dict[str, int]:
    """Its time of progress cannot tell a run that stopped: the sweep moves that
    every 15 minutes, also for a run that does nothing."""
    from apps.matches.models import BulkVoidRun

    late = Q(created_at__lt=now - BULK_VOID_LATE_AFTER)
    found: dict[str, int] = BulkVoidRun.objects.filter(
        finished_at__isnull=True
    ).aggregate(
        running=Count("pk", filter=~late),
        late=Count("pk", filter=late),
    )
    return found
