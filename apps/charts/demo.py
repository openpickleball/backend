"""Made-up data for the chart demo page (#805), with DEBUG on only.

``demo(step)`` gives the same data for the same step, and later data for
the next one, so the page can show what a refresh does. Some panels come,
go, move, and change state from step to step on purpose.
"""

import math
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from apps.charts.components import (
    CategoryHeatmap,
    ChartKind,
    ChartSeries,
    Heatmap,
    Marker,
    Meter,
    NumberTile,
    Point,
    RankingChart,
    RankingRow,
    Status,
    StatusTile,
    Threshold,
    TimeChart,
    Timeline,
    TimelineEvent,
    Unit,
)

MAX_STEP = 1000

START = datetime(2026, 11, 30, 0, 0, tzinfo=UTC)
FIVE_MINUTES = timedelta(minutes=5)
HOUR = timedelta(hours=1)
DAY = timedelta(days=1)
MARKUP = "</script><img src=x onerror=alert(1)> & \"quotes\" 'too'"
LONG = "list_the_matches_of_every_event_an_organizer_may_review_before_publishing"


@dataclass(frozen=True, slots=True)
class Demo:
    status_tiles: tuple[StatusTile, ...]
    number_tiles: tuple[NumberTile, ...]
    meters: tuple[Meter, ...]
    charts: tuple[TimeChart, ...]
    rankings: tuple[RankingChart, ...]
    changing: tuple[TimeChart, ...]
    heatmaps: tuple[Heatmap, ...]
    category_heatmaps: tuple[CategoryHeatmap, ...]
    timelines: tuple[Timeline, ...]


def _wave(index: int, height: float, length: float, offset: float = 0) -> float:
    """A made-up value that rises and falls, never below zero."""
    slow = math.sin(2 * math.pi * index / length + offset)
    fast = math.sin(index * 1.7 + offset)
    return round(height * (1.2 + slow + 0.2 * fast) / 2.4, 4)


def _points(
    step: int,
    count: int,
    every: timedelta,
    value: Callable[[int], float],
    *,
    gaps: frozenset[int] = frozenset(),
    incomplete: frozenset[int] = frozenset(),
) -> tuple[Point, ...]:
    """``count`` points that end later with each step."""
    return tuple(
        Point(
            START + index * every,
            None if index % count in gaps else value(index),
            incomplete=index % count in incomplete,
        )
        for index in range(step, step + count)
    )


def _waves(
    step: int,
    count: int,
    every: timedelta,
    height: float,
    length: float,
    offset: float = 0,
    *,
    whole: bool = False,
    gaps: frozenset[int] = frozenset(),
    incomplete: frozenset[int] = frozenset(),
) -> tuple[Point, ...]:
    def value(index: int) -> float:
        made_up = _wave(index, height, length, offset)
        return round(made_up) if whole else made_up

    return _points(step, count, every, value, gaps=gaps, incomplete=incomplete)


def _status_tiles(step: int) -> tuple[StatusTile, ...]:
    late = step % 2 == 1
    return (
        StatusTile("status-web", "Web", Status.OK, "Answers in 80 ms", href="#web"),
        StatusTile(
            "status-worker",
            "Worker",
            Status.PROBLEM if late else Status.WARNING,
            "No heartbeat for 20 minutes" if late else "Last heartbeat 9 minutes ago",
        ),
        StatusTile("status-email", "Email", Status.PROBLEM, "12 emails failed"),
        StatusTile("status-backup", "Backup", Status.UNAVAILABLE, "No answer"),
        StatusTile("status-push", "Push", Status.OFF, "No key is set"),
        StatusTile("status-pictures", "Pictures", Status.QUIET, "None since Monday"),
    )


def _number_tiles(step: int) -> tuple[NumberTile, ...]:
    points = _waves(step, 24, HOUR, 60, 24, whole=True, gaps=frozenset({6, 7}))
    before = "the 24 hours before"
    return (
        NumberTile(
            "number-tasks",
            "Tasks run",
            Unit.COUNT,
            1240 + step,
            1100,
            before,
            points,
            HOUR,
        ),
        NumberTile(
            "number-time",
            "Slowest answer",
            Unit.SECONDS,
            0.84,
            1.2,
            before,
            _waves(step, 24, HOUR, 0.9, 11),
            HOUR,
        ),
        NumberTile("number-plain", "Errors", Unit.COUNT, 3, 0, before),
        NumberTile("number-empty", "Uploads", Unit.COUNT, None, None, before),
        NumberTile(
            "number-failed", "Replays", Unit.COUNT, None, None, before, available=False
        ),
    )


def _meters(step: int) -> tuple[Meter, ...]:
    return (
        Meter("meter-disk", "Disk", Unit.BYTES, 4.2e9 + step * 1e8, 10e9, Status.OK),
        Meter("meter-memory", "Memory", Unit.BYTES, 0.86e9, 1e9, Status.WARNING),
        Meter("meter-connections", "Connections", Unit.COUNT, 24, 22, Status.PROBLEM),
        Meter(
            "meter-failed",
            "Cache",
            Unit.BYTES,
            None,
            1e9,
            Status.UNAVAILABLE,
            available=False,
        ),
    )


def _time_charts(step: int) -> tuple[TimeChart, ...]:
    def five_minutes(height: float, offset: float, *gaps: int) -> tuple[Point, ...]:
        return _waves(
            step, 288, FIVE_MINUTES, height, 200, offset, gaps=frozenset(gaps)
        )

    line_start = START + step * FIVE_MINUTES
    return (
        TimeChart(
            "answer-time",
            "Answer time, 24 hours",
            ChartKind.LINE,
            Unit.SECONDS,
            "Answer time",
            FIVE_MINUTES,
            [
                # One lone point between two gaps, and a longer gap.
                ChartSeries("p50", five_minutes(0.2, 0, 99, 101, *range(180, 200))),
                ChartSeries("p95", five_minutes(0.7, 1, *range(180, 200))),
            ],
            threshold=Threshold(0.5, "Slow"),
            markers=[
                Marker(line_start + 8 * HOUR, "Deploy v1.4.0"),
                Marker(line_start + 8.2 * HOUR, "Deploy v1.4.1"),
                Marker(line_start + 18 * HOUR, "Deploy v1.5.0"),
            ],
        ),
        TimeChart(
            "memory",
            "Memory, 7 days",
            ChartKind.AREA,
            Unit.BYTES,
            "Memory",
            HOUR,
            [
                ChartSeries(label, _waves(step, 168, HOUR, h, 60, h))
                for label, h in (("web", 400e6), ("worker", 250e6), ("beat", 90e6))
            ],
        ),
        TimeChart(
            "requests",
            "Requests by area, 30 days",
            ChartKind.STACKED_BARS,
            Unit.COUNT,
            "Requests",
            DAY,
            [
                ChartSeries(
                    label,
                    _waves(
                        step,
                        30,
                        DAY,
                        900 / (n + 1),
                        9,
                        n,
                        whole=True,
                        gaps=frozenset({12}),
                        incomplete=frozenset({20}),
                    ),
                )
                for n, label in enumerate(
                    ("app API", "partner API", "sign-in", "public", "admin", "other")
                )
            ],
            markers=[Marker(START + (step + 15) * DAY, "Deploy v1.5.0")],
        ),
        TimeChart(
            "database",
            "Database size, 13 months",
            ChartKind.LINE,
            Unit.BYTES,
            "Size",
            DAY,
            [
                ChartSeries(
                    "size",
                    _points(
                        step,
                        397,
                        DAY,
                        lambda index: 2e9 + index * 1.5e7,
                        incomplete=frozenset({100, 101}),
                    ),
                )
            ],
            threshold=Threshold(10e9, "Disk"),
        ),
        TimeChart(
            "markup",
            MARKUP,
            ChartKind.LINE,
            Unit.PERCENT,
            "Share",
            HOUR,
            [
                ChartSeries(MARKUP, _waves(step, 24, HOUR, 90, 9)),
                ChartSeries(LONG, _waves(step, 24, HOUR, 50, 7)),
            ],
            markers=[Marker(START + (step + 4) * HOUR, MARKUP)],
        ),
        TimeChart(
            "empty",
            "Webhooks, not sent yet",
            ChartKind.LINE,
            Unit.COUNT,
            "Webhooks",
            HOUR,
            [ChartSeries("sent", ())],
        ),
        TimeChart(
            "failed",
            "Emails, reading failed",
            ChartKind.LINE,
            Unit.COUNT,
            "Emails",
            HOUR,
            [ChartSeries("sent", ())],
            available=False,
        ),
    )


def _changing(step: int) -> tuple[TimeChart, ...]:
    """Three charts: one fills and empties, one comes and goes, and one
    changes its kind and its number of series. Their order turns around."""

    def chart(chart_id: str, title: str, series: int, kind: ChartKind) -> TimeChart:
        return TimeChart(
            chart_id,
            title,
            kind,
            Unit.COUNT,
            "Tasks",
            HOUR,
            [
                ChartSeries(
                    f"queue {n + 1}",
                    _waves(step, 24, HOUR, 40, 9, n, whole=True),
                )
                for n in range(series)
            ],
        )

    fills = chart("fills", "Fills and empties", 1, ChartKind.LINE)
    if step % 2 == 0:
        fills = TimeChart(
            "fills",
            "Fills and empties",
            ChartKind.LINE,
            Unit.COUNT,
            "Tasks",
            HOUR,
            [ChartSeries("queue 1", ())],
        )
    shown = [
        fills,
        chart(
            "turns",
            "Changes its kind and series",
            1 + step % 3,
            ChartKind.STACKED_BARS if step % 4 >= 2 else ChartKind.LINE,
        ),
    ]
    if step % 3 != 1:
        shown.append(chart("comes", "Comes and goes", 2, ChartKind.AREA))
    return tuple(shown if step % 2 == 0 else reversed(shown))


def _rankings(step: int) -> tuple[RankingChart, ...]:
    rows = [
        RankingRow(LONG, 2.4),
        RankingRow(MARKUP, 1.9),
        *(
            RankingRow(f"get_made_up_record_{n}", _wave(n + step, 1.5, 7))
            for n in range(6)
        ),
    ]
    return (
        RankingChart(
            "slowest", "Slowest operations", Unit.SECONDS, "Slowest answer", rows
        ),
        RankingChart("ranking-empty", "Failing tasks", Unit.COUNT, "Failures", ()),
    )


def demo(step: int) -> Demo:
    return Demo(
        status_tiles=_status_tiles(step),
        number_tiles=_number_tiles(step),
        meters=_meters(step),
        charts=_time_charts(step),
        rankings=_rankings(step),
        changing=_changing(step),
        heatmaps=(
            Heatmap(
                "errors-by-hour",
                "Errors by day and hour",
                Unit.COUNT,
                _points(
                    step + 5,
                    160,
                    HOUR,
                    lambda index: max(round(_wave(index, 30, 24)) - 8, 0),
                    gaps=frozenset({40, 41, 42}),
                ),
            ),
            Heatmap("heatmap-empty", "Refused requests", Unit.COUNT, ()),
        ),
        category_heatmaps=(
            CategoryHeatmap(
                "failures-by-task",
                "Failures by task and day",
                Unit.COUNT,
                "Task",
                [
                    ChartSeries(
                        label,
                        _points(
                            step,
                            30,
                            DAY,
                            lambda index, offset=offset: max(  # type: ignore[misc]
                                round(_wave(index, 12, 9, offset)) - 6, 0
                            ),
                            gaps=frozenset({12, 13}),
                        ),
                    )
                    for offset, label in enumerate(("send_email", LONG, MARKUP))
                ],
            ),
            CategoryHeatmap(
                "failures-by-task-empty", "Refusals by day", Unit.COUNT, "Name", ()
            ),
        ),
        timelines=(
            Timeline(
                "events",
                "Releases and replays",
                [
                    TimelineEvent(START + 9 * HOUR, "v1.4.0", "Release"),
                    TimelineEvent(START + 30 * HOUR, "Full replay, 41 s", "Replay"),
                    TimelineEvent(START + 40 * HOUR, MARKUP),
                    TimelineEvent(START + (50 + step) * HOUR, "v1.5.0", "Release"),
                ],
            ),
            Timeline("events-empty", "Backups", ()),
        ),
    )
