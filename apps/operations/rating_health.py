"""What the Ratings tab shows about live updates and replays (#812).

Three sources (ADR 0165):

- the stored samples, for the charts and for what only the sampling task may
  read: the engine snapshot is loaded there, at most once an hour (OD19).
  Nothing here loads it;
- the rows of the replays, which hold their own versions, times, and reasons
  (OD9, OD12), so no sample copies them;
- the rules behind the public rating status (``apps.ratings.freshness``).

No rating shows here, and no number in rating points: a sum of points under
one parameter set says nothing beside one under another (OD9). How many
matches a replay read, and why it ran, need ``matches.view_match`` (OD26).
"""

from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from functools import partial
from typing import TYPE_CHECKING, Any, Final

from django.db.models import Count, F, Max, Value, Window
from django.db.models.functions import Coalesce, Lag, TruncDate
from django.utils.timesince import timesince

from apps.charts.components import (
    ChartKind,
    ChartSeries,
    Marker,
    Point,
    Threshold,
    TimeChart,
    value_text,
)
from apps.operations import task_health
from apps.operations.collectors import (
    COUNTED_MATCHES,
    ENGINE_SNAPSHOT_SIZE,
    LIVE_UPDATES_REFUSED,
    OLDEST_UNRATED_AGE,
    PLAYERS_TOTAL,
    PROVISIONAL_RATINGS,
    RATING_DELAY,
    RATING_WAITS,
    REPLAY_REQUESTS_WAITING,
    SETTLED_RATINGS,
    UNRATED_MATCHES,
)
from apps.operations.dashboard import (
    Drawn,
    HistoryChart,
    Unavailable,
    View,
    time_text,
)
from apps.operations.percentiles import percentile_line
from apps.operations.registry import ALL_STAFF, Metric, Unit
from apps.operations.thresholds import (
    REDESIGN_COUNTED_MATCHES,
    REDESIGN_PLAYERS,
    REDESIGN_UPDATE_TIME,
    rating_delay,
)
from apps.ratings.freshness import RatingFreshness, rating_freshness
from apps.ratings.models import RatingReplay, RatingReplayRequest
from config import operations, response_times
from config.task_counters import UPDATE_RATINGS, WAIT_BOUNDS

if TYPE_CHECKING:
    from apps.operations.services import Series

_DAY: Final = timedelta(days=1)
# How old the newest sample of an hourly metric may be. A long replay holds
# the worker for up to 30 minutes, and an hour's sample can come late.
_HOURLY_KNOWN_FOR: Final = timedelta(hours=3)
# The daily and the weekly totals: the one before the newest may still serve
# until the next is stored.
_DAILY_KNOWN_FOR: Final = timedelta(days=2)
_WEEKLY_KNOWN_FOR: Final = timedelta(days=14)
_PERCENTILE_REFRESH: Final = "refresh-rating-percentiles"
_LEAST_DAYS: Final = 7
_LONGEST_SHOWN: Final = 10


# Now


def _freshness(view: View) -> RatingFreshness:
    return view.need("rating_freshness", rating_freshness)


def _hourly(view: View) -> dict[Metric, tuple[datetime, float]]:
    """The newest sample of what the hourly read of the snapshot found."""
    from apps.operations import services

    metrics = (UNRATED_MATCHES, OLDEST_UNRATED_AGE, ENGINE_SNAPSHOT_SIZE)
    found = view.need(
        "latest_rating_samples",
        lambda: services.read_latest(
            [metric.name for metric in metrics], view.now - _HOURLY_KNOWN_FOR
        ),
    )
    return {
        metric: found[metric.name, ""]
        for metric in metrics
        if (metric.name, "") in found
    }


def latest_change_text(view: View) -> str:
    at = view.need("latest_rating_change", operations._latest_rating_change)
    return time_text(at, view, none="No ratings yet")


def unrated_text(view: View) -> str:
    found = _hourly(view)
    if OLDEST_UNRATED_AGE not in found:
        return "not known"
    at, age = found[OLDEST_UNRATED_AGE]
    read = _read_in(at)
    recorded = timesince(at, at + timedelta(seconds=age))
    counted_at, count = found.get(UNRATED_MATCHES, (None, 0))
    if counted_at != at:
        # An older count is not the number now, and why there is no new one
        # says it in words (``operations.unrated_matches``).
        return (
            "not counted, because no match is rated yet or they wait for the "
            f"replay under the new parameters. The oldest was recorded {recorded} "
            f"before {read}"
        )
    if not count:
        return f"none {read}"
    return f"{count:,.0f}, the oldest recorded {recorded} before {read}"


def provisional_text(view: View) -> str:
    rows = view.need("provisional_ratings", operations._provisional_ratings)
    return ", ".join(f"{row.label} {row.count:,}" for row in rows) or "none"


def _read_in(at: datetime) -> str:
    """A sample has the time of its hour, not of the read."""
    return f"(read in the hour from {at.astimezone(UTC):%H:%M} UTC)"


def snapshot_text(view: View) -> str:
    """Its size from the hourly sample, and its last change from its row, which
    is read with the page. So the size says when it was read."""
    changed = _freshness(view).last_rating_update_at
    if changed is None:
        return "none yet"
    sampled = _hourly(view).get(ENGINE_SNAPSHOT_SIZE)
    return f"{_size_text(sampled, changed)}, last changed " + time_text(
        changed, view, none=""
    )


def _size_text(sampled: tuple[datetime, float] | None, changed: datetime) -> str:
    if sampled is None:
        return "size not known"
    at, size = sampled
    if size:
        # It is stored rounded up.
        return f"up to {value_text(Unit.BYTES, size)} {_read_in(at)}"
    if changed > at:
        # It may have been filled after the read.
        return "size not known yet"
    return f"empty {_read_in(at)}"


def requests_text(view: View) -> str:
    """One total, never by reason: a reason can be a dispute or a hold."""
    return f"{view.need('replay_requests', RatingReplayRequest.objects.count):,}"


def percentile_refresh_text(view: View) -> str:
    [job] = [
        one for one in task_health.job_statuses(view) if one.name == _PERCENTILE_REFRESH
    ]
    return time_text(job.since if job.succeeded else None, view, none="none known")


# The versions that a replay ran under

# Each field of ``RatingReplay`` with its name on a marker.
_VERSIONS: Final = {
    "engine_version": "engine",
    "spec_version": "spec",
    "config_version": "config",
    "params_version": "parameters",
}
_FINGERPRINT: Final = "config_fingerprint"


def version_changes() -> list[dict[str, Any]]:
    """Each replay whose versions differ from those of the replay before it,
    oldest first: ``created_at``, and ``now_`` and ``before_`` each version.

    Without a limit in time: that would hide the last replay from before a
    range, which the first one in it is compared with. The Activity tab shows
    the changes of the engine from here too.
    """
    fields = (*_VERSIONS, _FINGERPRINT)
    # The parameter set may be NULL, and no stored one is empty.
    known = {name: Coalesce(F(name), Value("")) for name in fields}
    rows = (
        RatingReplay.objects.annotate(
            **{f"now_{name}": value for name, value in known.items()},
            **{
                f"before_{name}": Window(Lag(value), order_by=["created_at", "id"])
                for name, value in known.items()
            },
        )
        # The first replay has none before it, so it is no change.
        .filter(**{"before_engine_version__isnull": False})
        .exclude(**{f"before_{name}": F(f"now_{name}") for name in fields})
        .order_by("created_at", "id")
        .values(
            "created_at",
            *(f"{prefix}_{name}" for prefix in ("now", "before") for name in fields),
        )
    )
    return list(rows)


def _change_text(row: dict[str, Any]) -> str:
    changed = [
        f"{word} {row[f'now_{name}'] or 'not named'}"
        for name, word in _VERSIONS.items()
        if row[f"now_{name}"] != row[f"before_{name}"]
    ]
    # Another version nearly always brings another fingerprint.
    return ", ".join(changed) or f"config fingerprint {row[f'now_{_FINGERPRINT}']}"


def version_markers(view: View) -> tuple[Marker, ...]:
    """A marker at each replay that ran under other versions than the one
    before it. A chart leaves out those from before its first step."""
    return tuple(
        Marker(row["created_at"], f"Ratings: {_change_text(row)}")
        for row in view.need("rating_versions", version_changes)
    )


def _section_markers(view: View) -> tuple[Marker, ...]:
    """What the history charts of the tab show, also when one read fails."""
    from apps.operations.releases import page_markers

    try:
        versions = version_markers(view)
    except Unavailable:
        versions = ()
    return (*page_markers(view), *versions)


# Replays


def replays(view: View) -> dict[str, Any]:
    return {"replays": view.need("recent_replays", operations._recent_replays)}


def _days(view: View) -> list[date]:
    """The UTC days of the sections, today last. A day is the shortest step of
    a replay chart, so the shorter ranges show a week."""
    today = view.now.astimezone(UTC).date()
    count = max(_LEAST_DAYS, view.time_range.length.days)
    return [today - n * _DAY for n in reversed(range(count))]


def _midnight(day: date) -> datetime:
    return datetime.combine(day, time(0), UTC)


def _replays_since(day: date) -> Any:
    """The replays from a day on, each with its UTC ``day``."""
    return RatingReplay.objects.filter(created_at__gte=_midnight(day)).annotate(
        day=TruncDate("created_at", tzinfo=UTC)
    )


def _day_chart(
    view: View,
    id: str,
    title: str,
    unit: Unit,
    y_label: str,
    lines: dict[str, Callable[[date], float | None]],
) -> TimeChart:
    """Bars for each UTC day of the sections."""
    return TimeChart(
        id=id,
        title=title,
        kind=ChartKind.STACKED_BARS,
        unit=unit,
        y_label=y_label,
        step=_DAY,
        series=[
            ChartSeries(
                label, tuple(Point(_midnight(day), value(day)) for day in _days(view))
            )
            for label, value in lines.items()
        ],
        markers=_section_markers(view),
    )


def run_times(view: View) -> dict[str, Any]:
    """The longest replay of each day. A day without one has no run time."""

    def read() -> dict[date, timedelta]:
        found = (
            _replays_since(_days(view)[0])
            .filter(duration__isnull=False)
            .order_by()
            .values_list("day")
            .annotate(longest=Max("duration"))
        )
        return dict(found)

    longest = view.need("replay_run_times", read)

    def seconds(day: date) -> float | None:
        found = longest.get(day)
        return None if found is None else found.total_seconds()

    return {
        "chart": _day_chart(
            view,
            "replay-run-times",
            "Longest replay of each day",
            Unit.SECONDS,
            "Run time",
            {"Longest replay": seconds},
        )
    }


# Each group of reasons, with the names that ``RatingReplay.reasons`` stores.
# A chart has at most six series.
REASON_GROUPS: Final = (
    ("Voided or corrected", ("void", "edit")),
    ("Disputed, held, or released", ("dispute", "hold", "release")),
    ("Late match", ("late",)),
    ("Live update could not rate it", ("replay_needed",)),
    ("Scheduled", ("scheduled",)),
    ("Run by hand", ("recompute",)),
)


@dataclass(frozen=True, slots=True)
class LongestReplay:
    day: date
    considered: str
    counted: str
    run_time: str
    # The run time for each 1,000 matches considered, or empty without one.
    per_thousand: str


def _longest_replays(since: date) -> list[LongestReplay]:
    rows = (
        _replays_since(since)
        .order_by("-day", F("duration").desc(nulls_last=True), "-id")
        .distinct("day")
        .values("day", "matches_considered", "matches_counted", "duration")
    )
    return [_longest_row(row) for row in rows[:_LONGEST_SHOWN]]


def _longest_row(row: dict[str, Any]) -> LongestReplay:
    considered: int = row["matches_considered"]
    duration: timedelta | None = row["duration"]
    run_time, per_thousand = "not recorded", ""
    if duration is not None:
        seconds = duration.total_seconds()
        run_time = value_text(Unit.SECONDS, seconds)
        if considered:
            per_thousand = value_text(Unit.SECONDS, 1000 * seconds / considered)
    return LongestReplay(
        day=row["day"],
        considered=f"{considered:,}",
        counted=f"{row['matches_counted']:,}",
        run_time=run_time,
        per_thousand=per_thousand,
    )


def by_reason(view: View) -> dict[str, Any]:
    """Why the replays of each day ran, and how large the longest ones were."""
    since = _days(view)[0]

    def read() -> list[tuple[date, list[str] | None, int]]:
        return list(
            _replays_since(since)
            .order_by()
            .values_list("day", "reasons")
            .annotate(count=Count("pk"))
        )

    counts: Counter[tuple[str, date]] = Counter()
    without_reason = 0
    for day, reasons, count in view.need("replay_reasons", read):
        if reasons is None:
            without_reason += count
            continue
        for title, names in REASON_GROUPS:
            if not set(names).isdisjoint(reasons):
                counts[title, day] += count

    def in_group(title: str, day: date) -> float:
        return counts[title, day]

    return {
        "chart": _day_chart(
            view,
            "replays-by-reason",
            "Replays of each day by reason",
            Unit.COUNT,
            "Replays",
            {title: partial(in_group, title) for title, _ in REASON_GROUPS},
        ),
        "without_reason": without_reason,
        "longest": view.need("longest_replays", lambda: _longest_replays(since)),
    }


# When to redesign the updates


@dataclass(frozen=True, slots=True)
class RedesignPoint:
    """One number beside the point at which the work of #703 starts."""

    title: str
    # Empty when it is not known.
    now: str
    point: str
    word: str


def _newest_total(view: View, metric: Metric, known_for: timedelta) -> float | None:
    from apps.operations import services

    since = view.now.astimezone(UTC).date() - known_for
    found = view.need(
        f"newest_{metric.name}",
        lambda: services.read_latest_days([metric.name], since),
    )
    return found[metric.name, ""][1] if found else None


def _delayed(view: View) -> float | None:
    """Whether ratings are late, or None when that would say nothing about how
    heavy the updates are: the worker is down, or the loaded config has no
    snapshot, so every counted match waits for the replay under its parameters."""
    beat = view.heartbeat
    if beat is None or beat.late:
        return None
    freshness = _freshness(view)
    # The time of the snapshot's row, so None means that there is no row.
    if freshness.last_rating_update_at is None:
        return None
    return float(freshness.status == "delayed")


def _count_text(value: float) -> str:
    return value_text(Unit.COUNT, value)


def _seconds_text(value: float) -> str:
    return value_text(Unit.SECONDS, value)


# Each row: its title, who may see it, how to read it, its point, and how to
# write both.
_REDESIGN_POINTS: Final[
    tuple[
        tuple[
            str,
            str,
            Callable[[View], float | None],
            float,
            Callable[[float], str],
        ],
        ...,
    ]
] = (
    (
        "Players",
        PLAYERS_TOTAL.seen_by,
        lambda view: _newest_total(view, PLAYERS_TOTAL, _WEEKLY_KNOWN_FOR),
        REDESIGN_PLAYERS,
        _count_text,
    ),
    (
        "Counted matches",
        COUNTED_MATCHES.seen_by,
        lambda view: _newest_total(view, COUNTED_MATCHES, _DAILY_KNOWN_FOR),
        REDESIGN_COUNTED_MATCHES,
        _count_text,
    ),
    (
        "Average run time of a live update, 7 days",
        ALL_STAFF,
        lambda view: task_health.average_of_a_week(view, UPDATE_RATINGS),
        REDESIGN_UPDATE_TIME.total_seconds(),
        _seconds_text,
    ),
    (
        "Ratings now",
        ALL_STAFF,
        _delayed,
        1,
        lambda value: "Delayed" if value else "On time",
    ),
)


def redesign(view: View) -> dict[str, Any]:
    """The points where #703 starts. A row that a person may not see is not
    read, and nothing says that it is missing (OD26)."""
    rows = []
    for title, seen_by, read, point, text in _REDESIGN_POINTS:
        if not view.may_see(seen_by):
            continue
        try:
            value = read(view)
        except Unavailable:
            value = None
        if value is None:
            now, word = "", "not known"
        else:
            now, word = text(value), "reached" if value >= point else "below"
        rows.append(RedesignPoint(title, now, text(point), word))
    return {"rows": rows}


# Charts


def _waits(found: "Sequence[Series]") -> list[ChartSeries]:
    """OD30: worked out from the counts of the whole step."""
    work_out = partial(response_times.percentile, bounds=WAIT_BOUNDS)
    return [
        percentile_line(f"about p{share * 100:.0f}", found, share, work_out)
        for share in (0.5, 0.95)
    ]


def _by_format(found: "Sequence[Series]") -> list[ChartSeries]:
    return [ChartSeries(one.label.capitalize(), one.points) for one in found]


def _chart(
    id: str, title: str, metric: Metric, y_label: str, **kwargs: Any
) -> HistoryChart:
    """A history chart that also marks the changes of a version."""
    return HistoryChart(
        id, title, metric.name, y_label, markers=version_markers, **kwargs
    )


CHARTS: Final[tuple[HistoryChart, ...]] = (
    _chart(
        "rating-delay",
        "Age of the oldest change not in the ratings",
        RATING_DELAY,
        "Age",
        series_label="Oldest change",
        threshold=lambda: Threshold(rating_delay().total_seconds(), "Late"),
    ),
    _chart(
        "rating-waits",
        "Time from a match counting to its live rating update, without matches "
        "that a replay rated",
        RATING_WAITS,
        "Time",
        drawn=Drawn(Unit.SECONDS, _waits),
    ),
    _chart(
        "unrated-matches",
        "Counted matches not rated yet",
        UNRATED_MATCHES,
        "Matches",
        series_label="Unrated matches",
    ),
    _chart(
        "oldest-unrated-age",
        "Time since the oldest unrated match was recorded",
        OLDEST_UNRATED_AGE,
        "Age",
        series_label="Oldest unrated match",
    ),
    _chart(
        "replay-requests-waiting",
        "Replay requests waiting",
        REPLAY_REQUESTS_WAITING,
        "Requests",
        series_label="Requests",
    ),
    _chart(
        "live-updates-refused",
        "Matches the engine refused in a live update",
        LIVE_UPDATES_REFUSED,
        "Matches",
        series_label="Refused",
    ),
    _chart(
        "engine-snapshot-size",
        "Size of the engine snapshot, rounded up to 100 KB",
        ENGINE_SNAPSHOT_SIZE,
        "Size",
        series_label="Snapshot",
    ),
    _chart(
        "provisional-ratings",
        "Provisional ratings",
        PROVISIONAL_RATINGS,
        "Ratings",
        drawn=Drawn(Unit.COUNT, _by_format),
    ),
    _chart(
        "settled-ratings",
        "Settled ratings",
        SETTLED_RATINGS,
        "Ratings",
        drawn=Drawn(Unit.COUNT, _by_format),
    ),
)
