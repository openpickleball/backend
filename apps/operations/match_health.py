"""What the Matches tab shows (#813, ADR 0165: OD3, OD7, OD8, OD26).

Everything comes from the stored samples of ``match_records.py``, so no match is
counted while a page opens. How matches ended comes from the stored counts of
Audit Events, so that one part needs their permission, and every other part the
one of the match list. Nothing here names a match, a person, or an application.
"""

from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime, time, timedelta
from functools import partial
from typing import Any, Final

from django.urls import reverse

from apps.audit.models import AuditAction
from apps.charts.components import (
    ChartKind,
    ChartSeries,
    Heatmap,
    Point,
    RankingChart,
    RankingRow,
    Status,
    TimeChart,
    value_text,
)
from apps.matches.models import FlagRule, MatchStatus
from apps.operations import registry, services
from apps.operations.activity import _days_of, _length, _period
from apps.operations.collectors import (
    AUDIT_ACTIONS,
    AUDIT_EVENTS,
    BULK_VOIDS_FINISHED,
    BULK_VOIDS_OPEN,
    CONFIRM_TIMES,
    COUNTED_BY_SOURCE,
    HELD_MATCHES,
    MATCHES_BY_STATE,
    MATCHES_RECORDED,
    MATCHES_RECORDED_BY_HOUR,
    OLDEST_DISPUTE,
    OLDEST_HOLD,
    OLDEST_VOID_DISPUTE,
    OPEN_DISPUTES,
    OPEN_VOID_DISPUTES,
    RESULTS_FILE_ERRORS,
    RESULTS_FILE_ROWS,
    RESULTS_FILE_TIMES,
    RESULTS_FILES,
    UNUSUAL_FLAGS,
    VIEW_AUDIT_EVENTS,
    VIEW_MATCHES,
)
from apps.operations.dashboard import (
    Drawn,
    Fact,
    Finding,
    HistoryChart,
    Runbook,
    Section,
    Unavailable,
    Value,
    View,
)
from apps.operations.match_records import CONFIRM_BOUNDS, DISPUTED
from apps.operations.percentiles import percentile_line
from apps.operations.registry import Metric, Unit
from apps.operations.releases import page_markers
from apps.operations.services import Series, TimeRange
from apps.operations.thresholds import LEAST_CONFIRMED, QUEUE_WAITING_KNOWN_FOR
from config import response_times
from config.task_counters import WAIT_BOUNDS

_DAY: Final = timedelta(days=1)
_HOUR: Final = timedelta(hours=1)

NOTE: Final = (
    "What is open is counted once an hour, and the counted matches once a day, soon "
    "after 00:00 UTC. The rest is for whole hours or UTC days that ended. A "
    "correction, or a match that restores a voided one, is not recorded again, but it "
    "is the one that counts. p50 and p95 are estimates from counts in ranges."
)

# Now

# What each hourly number counts, for the status when it is not known.
_COUNTED: Final[Mapping[Metric, str]] = {
    OPEN_DISPUTES: "open disputes",
    HELD_MATCHES: "held matches",
    OPEN_VOID_DISPUTES: "open void disputes",
    BULK_VOIDS_OPEN: "bulk voids",
}


def _hourly(view: View) -> dict[tuple[str, str], tuple[datetime, float]]:
    """The newest sample of what is open, none from an older hour."""
    metrics = (
        *_COUNTED,
        *(OLDEST_DISPUTE, OLDEST_HOLD, OLDEST_VOID_DISPUTE, MATCHES_BY_STATE),
    )
    return view.need(
        "match_samples",
        lambda: services.read_latest(
            [metric.name for metric in metrics], view.now - QUEUE_WAITING_KNOWN_FOR
        ),
    )


def judge(view: View) -> Finding:
    """Disputes and holds are never a problem: the players and the Organizer
    settle them, and moderators review no single match (ADR 0034). A bulk void
    that does not finish needs somebody."""
    if not view.may_see(VIEW_MATCHES):
        return Finding(Status.OK, "Nothing is checked here.")
    found = _hourly(view)
    _, late = found.get((BULK_VOIDS_OPEN.name, "late"), (None, 0))
    if late:
        return Finding(
            Status.WARNING,
            f"Bulk voids unfinished after an hour: {late:,.0f}.",
            Runbook.BULK_VOID,
        )
    known = {metric for metric, _ in found}
    unknown = [text for metric, text in _COUNTED.items() if metric.name not in known]
    if unknown:
        return Finding(
            Status.UNAVAILABLE,
            "The matches have no recent count."
            if len(unknown) == len(_COUNTED)
            else f"No recent count of: {', '.join(unknown)}.",
            Runbook.OPERATIONS_PAGE,
        )
    _, disputes = found[OPEN_DISPUTES.name, ""]
    _, held = found[HELD_MATCHES.name, ""]
    return Finding(
        Status.OK, f"Open disputes: {disputes:,.0f}. Held matches: {held:,.0f}."
    )


def _open_text(count: Metric, age: Metric, view: View) -> str:
    found = _hourly(view)
    if (count.name, "") not in found:
        raise Unavailable
    at, number = found[count.name, ""]
    if not number:
        return "None"
    aged_at, seconds = found.get((age.name, ""), (None, 0))
    if aged_at != at:
        return f"{number:,.0f}, for how long is not known"
    return f"{number:,.0f}, the oldest for {_length(seconds, view)}"


def _open_fact(title: str, count: Metric, age: Metric, *, listed: bool) -> Fact:
    """``listed`` says that the match list can show them."""

    def read(view: View) -> Value:
        text = _open_text(count, age, view)
        if not listed:
            return Value(text)
        changelist = reverse("admin:matches_match_changelist")
        return Value(text, href=f"{changelist}?held=yes", link="Review")

    return Fact(title, VIEW_MATCHES, read)


def _bulk_voids_text(view: View) -> str:
    found = _hourly(view)
    try:
        running, late = (
            found[BULK_VOIDS_OPEN.name, label][1] for label in ("running", "late")
        )
    except KeyError:
        raise Unavailable from None
    return f"{running:,.0f} running, {late:,.0f} unfinished after an hour"


def _confirm_percentile(counts: Mapping[str, float], share: float) -> float | None:
    """None for few matches: it would describe one, and how fast its players
    answered."""
    if sum(counts.values()) < LEAST_CONFIRMED:
        return None
    return response_times.percentile(counts, share, CONFIRM_BOUNDS)


def _confirm_text(view: View) -> str:
    """Always 30 whole days, whatever time range is chosen."""
    totals = view.need(
        "confirm_times_of_30_days",
        lambda: services.read_totals([CONFIRM_TIMES.name], TimeRange.MONTH),
    )
    if not totals:
        raise Unavailable
    counts = {label: count for (_, label), count in totals.items()}
    p50, p95 = (_confirm_percentile(counts, share) for share in (0.5, 0.95))
    if p50 is None or p95 is None:
        return f"Too few in the past 30 days to say (fewer than {LEAST_CONFIRMED})"
    return (
        f"In the past 30 days, p50 about {value_text(Unit.SECONDS, p50)} "
        f"and p95 about {value_text(Unit.SECONDS, p95)}"
    )


FACTS: Final = (
    _open_fact("Open disputes", OPEN_DISPUTES, OLDEST_DISPUTE, listed=True),
    _open_fact("Held matches", HELD_MATCHES, OLDEST_HOLD, listed=True),
    _open_fact(
        "Open void disputes", OPEN_VOID_DISPUTES, OLDEST_VOID_DISPUTE, listed=False
    ),
    Fact("Bulk voids", VIEW_MATCHES, _bulk_voids_text),
    Fact("Time to confirm", VIEW_MATCHES, _confirm_text),
)


# The sections


def _states(view: View) -> dict[str, Any]:
    found = _hourly(view)
    series = {
        **{state: (MATCHES_BY_STATE.name, state) for state in MATCHES_BY_STATE.labels},
        # One collector stores both, so they are of the same hour.
        DISPUTED: (OPEN_DISPUTES.name, ""),
    }
    if not found.keys() >= set(series.values()):
        raise Unavailable
    at, _ = found[OPEN_DISPUTES.name, ""]
    return {
        "chart": RankingChart(
            "matches-by-state",
            "Matches now in each state",
            Unit.COUNT,
            "Matches",
            [
                RankingRow(str(MatchStatus(state).label), found[key][1])
                for state, key in series.items()
            ],
        ),
        "hour": f"{at.astimezone(UTC):%Y-%m-%d %H:%M} UTC",
    }


def _hours(view: View) -> dict[str, Any]:
    """Always 30 days, whatever the range: a day is a row, today last."""
    name = MATCHES_RECORDED_BY_HOUR.name
    first = registry.floor(view.now, _DAY) - (services.SAMPLE_DAYS - 1) * _DAY
    found = view.need("match_hours", lambda: services.read_samples([name], first))
    # The end of the hours to show. The last one may not be stored yet, and then
    # it is no gap.
    end = registry.floor(view.now, _HOUR)
    if (name, end - _HOUR) not in found and view.now < end + services.STORED_WITHIN:
        end -= _HOUR
    times = (first + n * _HOUR for n in range((end - first) // _HOUR))
    return {
        "chart": Heatmap(
            "matches-recorded-by-hour",
            "Matches recorded in each hour",
            Unit.COUNT,
            [Point(at, found.get((name, at))) for at in times],
        )
    }


_FILE_TITLES: Final[Mapping[str, str]] = {
    "received": "Received",
    "processed": "Processed",
    "failed": "Failed",
}
_ROW_TITLES: Final[Mapping[str, str]] = {
    "recorded": "Recorded",
    "duplicate": "Duplicate",
    "failed": "Failed",
}
_ERROR_TITLES: Final[Mapping[str, str]] = {
    "not_utf8": "Not saved as UTF-8",
    "malformed": "Not a valid CSV file",
    "bad_header": "Wrong columns",
    "no_rows": "No match rows",
    "too_many_rows": "Too many match rows",
    "expired": "Not processed in time",
    "voided": "Voided while it was read",
    "other": "Another error",
}


def _results_files(view: View) -> dict[str, Any]:
    metrics = (RESULTS_FILES, RESULTS_FILE_ROWS, RESULTS_FILE_ERRORS)
    totals = view.need(
        "results_files_totals",
        lambda: services.read_totals(
            [metric.name for metric in metrics], view.time_range
        ),
    )
    shown = services.shown_days(_days_of(view.time_range), view.now)
    counted = view.need(
        "results_files_days",
        lambda: {
            day
            for _, day in services.read_days(
                RESULTS_FILES.name, _days_of(view.time_range)
            )
        },
    )

    def rows(metric: Metric, titles: Mapping[str, str]) -> list[tuple[str, str]]:
        return [
            (title, f"{totals[metric.name, label]:,.0f}")
            for label, title in titles.items()
            if (metric.name, label) in totals
        ]

    return {
        "files": rows(RESULTS_FILES, _FILE_TITLES),
        "rows": rows(RESULTS_FILE_ROWS, _ROW_TITLES),
        # It stores no zeros.
        "errors": rows(RESULTS_FILE_ERRORS, _ERROR_TITLES),
        "period": _period(shown),
        "missing": len(set(shown) - counted),
    }


# How a match may end, with the action of its Audit Event.
_ENDS: Final[Mapping[str, str]] = {
    AuditAction.MATCH_CONFIRM: "Confirmed",
    AuditAction.MATCH_DISPUTE: "Disputed",
    AuditAction.MATCH_VOID: "Voided",
    AuditAction.MATCH_EXPIRE: "Expired",
}


def _ends(view: View) -> dict[str, Any]:
    """From the counts that the Activity tab shows by action (OD7). They store no
    zeros, but the groups have a row for each day that is counted."""
    days = _days_of(view.time_range)
    found = view.need(
        "match_ends",
        lambda: services.read_days(AUDIT_ACTIONS.name, days, labels=_ENDS),
    )
    counted = view.need(
        "match_ends_days",
        lambda: {day for _, day in services.read_days(AUDIT_EVENTS.name, days)},
    )
    shown = services.shown_days(days, view.now)
    return {
        "chart": TimeChart(
            id="matches-ended",
            title="Matches of each day by how they ended",
            kind=ChartKind.STACKED_BARS,
            unit=Unit.COUNT,
            y_label="Matches",
            step=_DAY,
            series=[
                ChartSeries(
                    title,
                    [
                        Point(
                            datetime.combine(day, time(), UTC),
                            found.get((action, day), 0) if day in counted else None,
                        )
                        for day in shown
                    ],
                )
                for action, title in _ENDS.items()
            ],
            markers=page_markers(view),
        )
    }


SECTIONS: Final = (
    Section(
        "Matches by state",
        VIEW_MATCHES,
        "admin/operations/match_states.html",
        _states,
    ),
    Section(
        "Matches recorded by day and hour",
        VIEW_MATCHES,
        "admin/operations/match_hours.html",
        _hours,
    ),
    Section(
        "Results files",
        VIEW_MATCHES,
        "admin/operations/results_files.html",
        _results_files,
        uses_range=True,
    ),
    Section(
        "How matches ended",
        VIEW_AUDIT_EVENTS,
        "admin/operations/match_ends.html",
        _ends,
        uses_range=True,
    ),
)


# The charts

_SOURCE_TITLES: Final[Mapping[str, str]] = {
    "player": "Players",
    "organizer": "Organizers",
    "results_file": "Results files",
    "partner_app": "Partner apps",
}
_FORMAT_TITLES: Final[Mapping[str, str]] = {"singles": "Singles", "doubles": "Doubles"}
_RUN_TITLES: Final[Mapping[str, str]] = {
    "running": "Under an hour",
    "late": "Unfinished after an hour",
}


def _added(parts: Sequence[Series]) -> list[Point]:
    """The sum of the parts at each time, a gap where one of them is."""
    return [
        Point(
            step[0].at,
            None
            if any(point.value is None for point in step)
            else sum(point.value or 0 for point in step),
            any(point.incomplete for point in step),
        )
        # Every part of a step is stored together. Only made-up history may lack
        # some, and then the newest step can be missing from one.
        for step in zip(*(one.points for one in parts), strict=False)
    ]


def _parts_of(
    place: int, titles: Mapping[str, str]
) -> Callable[[Sequence[Series]], list[ChartSeries]]:
    """A line for each source (place 0 of the label) or each format (place 1)."""

    def lines(found: Sequence[Series]) -> list[ChartSeries]:
        return [
            ChartSeries(
                title, _added([o for o in found if o.label.split(".")[place] == name])
            )
            for name, title in titles.items()
        ]

    return lines


_by_source: Final = _parts_of(0, _SOURCE_TITLES)
_by_format: Final = _parts_of(1, _FORMAT_TITLES)


def _named(titles: Mapping[str, str], found: Sequence[Series]) -> list[ChartSeries]:
    return [ChartSeries(titles[one.label], one.points) for one in found]


def _percentiles(
    work_out: Callable[[Mapping[str, float], float], float | None],
    found: Sequence[Series],
) -> list[ChartSeries]:
    return [
        percentile_line(f"about p{share * 100:.0f}", found, share, work_out)
        for share in (0.5, 0.95)
    ]


def _bars(
    id: str,
    title: str,
    metric: Metric,
    y_label: str,
    lines: Callable[[Sequence[Series]], list[ChartSeries]] | None = None,
    **options: Any,
) -> HistoryChart:
    return HistoryChart(
        id,
        title,
        metric.name,
        y_label,
        kind=ChartKind.STACKED_BARS,
        drawn=None if lines is None else Drawn(Unit.COUNT, lines),
        **options,
    )


CHARTS: Final = (
    _bars(
        "matches-recorded-by-source",
        "Matches recorded each day by source",
        MATCHES_RECORDED,
        "Matches",
        _by_source,
        on_overview=True,
    ),
    _bars(
        "matches-recorded-by-format",
        "Matches recorded each day in singles and doubles",
        MATCHES_RECORDED,
        "Matches",
        _by_format,
    ),
    _bars(
        "counted-matches-by-source",
        "Counted matches by source",
        COUNTED_BY_SOURCE,
        "Matches",
        _by_source,
    ),
    _bars(
        "counted-matches-by-format",
        "Counted matches in singles and doubles",
        COUNTED_BY_SOURCE,
        "Matches",
        _by_format,
    ),
    HistoryChart(
        "open-match-cases",
        "Matches that somebody has to settle",
        OPEN_DISPUTES.name,
        "Matches",
        series_label="Disputes",
        also=(
            (HELD_MATCHES.name, "Held matches"),
            (OPEN_VOID_DISPUTES.name, "Disputes of a void"),
        ),
    ),
    HistoryChart(
        "oldest-match-case",
        "Age of the oldest match that somebody has to settle",
        OLDEST_DISPUTE.name,
        "Age",
        series_label="Disputes",
        also=(
            (OLDEST_HOLD.name, "Held matches"),
            (OLDEST_VOID_DISPUTE.name, "Disputes of a void"),
        ),
    ),
    HistoryChart(
        "match-confirm-times",
        "Time from recorded to confirmed by both teams",
        CONFIRM_TIMES.name,
        "Time",
        drawn=Drawn(Unit.SECONDS, partial(_percentiles, _confirm_percentile)),
    ),
    _bars(
        "unusual-flags",
        "Unusual submission flags of each day by rule",
        UNUSUAL_FLAGS,
        "Flags",
        partial(_named, {rule.value: str(rule.label) for rule in FlagRule}),
    ),
    HistoryChart(
        "results-files",
        "Results files of each day",
        RESULTS_FILES.name,
        "Files",
        drawn=Drawn(Unit.COUNT, partial(_named, _FILE_TITLES)),
    ),
    _bars(
        "results-file-rows",
        "Rows of results files of each day by result",
        RESULTS_FILE_ROWS,
        "Rows",
        partial(_named, _ROW_TITLES),
    ),
    HistoryChart(
        "results-file-times",
        "Time from upload to processed for results files",
        RESULTS_FILE_TIMES.name,
        "Time",
        drawn=Drawn(
            Unit.SECONDS,
            partial(
                _percentiles, partial(response_times.percentile, bounds=WAIT_BOUNDS)
            ),
        ),
    ),
    _bars(
        "bulk-voids-open",
        "Bulk voids that are not finished",
        BULK_VOIDS_OPEN,
        "Bulk voids",
        partial(_named, _RUN_TITLES),
    ),
    _bars(
        "bulk-voids-finished",
        "Bulk voids finished each day",
        BULK_VOIDS_FINISHED,
        "Bulk voids",
        series_label="Finished",
    ),
)
