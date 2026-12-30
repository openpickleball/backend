"""The chart components: what they refuse, their numbers, and their text (#805)."""

import json
from datetime import UTC, datetime, timedelta, timezone
from typing import Any

import pytest

from apps.charts.components import (
    MAX_SERIES,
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
    value_text,
)
from apps.operations.registry import Unit as MetricUnit

START = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
STEP = timedelta(minutes=5)
NAIVE = datetime(2026, 12, 1, 10, 0)


def points(
    *values: float | None, start: datetime = START, step: timedelta = STEP
) -> tuple[Point, ...]:
    return tuple(
        Point(start + index * step, value) for index, value in enumerate(values)
    )


def chart(*series: ChartSeries, **fields: Any) -> TimeChart:
    defaults: dict[str, Any] = {
        "id": "waiting",
        "title": "Tasks waiting",
        "kind": ChartKind.LINE,
        "unit": Unit.COUNT,
        "y_label": "Tasks",
        "step": STEP,
        "series": series or (ChartSeries("email", points(1, 2, 3)),),
    }
    return TimeChart(**{**defaults, **fields})


# Mistakes in the code that builds a component


@pytest.mark.parametrize(
    "bad", ["", "Email", "1a", "a--b", "-a", "a-", "a_b", "a b", 'a"b', "a\n"]
)
def test_a_bad_id_is_refused(bad: str) -> None:
    with pytest.raises(ValueError, match="id"):
        chart(id=bad)
    with pytest.raises(ValueError, match="id"):
        StatusTile(bad, "Worker", Status.OK, "Fine")


def test_an_empty_title_is_refused() -> None:
    with pytest.raises(ValueError, match="title"):
        chart(title=" ")


@pytest.mark.parametrize(
    "build",
    [
        lambda: Point(NAIVE, 1),
        lambda: Marker(NAIVE, "v1"),
        lambda: TimelineEvent(NAIVE, "Release"),
    ],
)
def test_a_naive_time_is_refused(build: Any) -> None:
    with pytest.raises(ValueError, match="time zone"):
        build()


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")])
def test_a_number_that_is_not_finite_is_refused(bad: float) -> None:
    for build in (
        lambda: Point(START, bad),
        lambda: Threshold(bad, "Limit"),
        lambda: RankingRow("a", bad),
        lambda: NumberTile("n", "N", Unit.COUNT, bad, None, "the day before"),
        lambda: NumberTile("n", "N", Unit.COUNT, 1, bad, "the day before"),
        lambda: Meter("m", "M", Unit.COUNT, bad, 10, Status.OK),
        lambda: Meter("m", "M", Unit.COUNT, 1, bad, Status.OK),
    ):
        with pytest.raises(ValueError, match="finite"):
            build()


def test_points_from_another_app_are_checked_too() -> None:
    class Other:
        at = NAIVE
        value = 1.0
        incomplete = False

    with pytest.raises(ValueError, match="time zone"):
        chart(ChartSeries("email", (Other(),)))


def test_a_skipped_time_is_refused_because_it_would_hide_a_gap() -> None:
    with pytest.raises(ValueError, match="step apart"):
        chart(ChartSeries("email", (*points(1, 2), Point(START + 3 * STEP, 3))))


def test_times_out_of_order_are_refused() -> None:
    with pytest.raises(ValueError, match="step apart"):
        chart(ChartSeries("email", points(1, 2)[::-1]))


def test_series_with_different_times_are_refused() -> None:
    with pytest.raises(ValueError, match="same times"):
        chart(ChartSeries("a", points(1, 2, 3)), ChartSeries("b", points(1)))


def test_more_series_than_colors_are_refused() -> None:
    many = [ChartSeries(f"s{n}", points(1)) for n in range(MAX_SERIES + 1)]
    chart(*many[:-1])
    with pytest.raises(ValueError, match="series"):
        chart(*many)


def test_no_series_and_two_series_of_one_name_are_refused() -> None:
    with pytest.raises(ValueError, match="series"):
        chart(series=())
    with pytest.raises(ValueError, match="label"):
        chart(ChartSeries("a", points(1)), ChartSeries("a", points(2)))


def test_a_step_that_is_not_positive_is_refused() -> None:
    with pytest.raises(ValueError, match="step"):
        chart(step=timedelta(0))


def test_a_sparkline_without_a_step_is_refused() -> None:
    with pytest.raises(ValueError, match="step"):
        NumberTile("n", "N", Unit.COUNT, 1, 1, "the day before", points(1, 2))


def test_a_limit_of_zero_is_refused() -> None:
    with pytest.raises(ValueError, match="limit"):
        Meter("disk", "Disk", Unit.BYTES, 1, 0, Status.OK)


def test_a_heatmap_point_that_is_not_on_the_hour_is_refused() -> None:
    late = START + timedelta(minutes=30)
    with pytest.raises(ValueError, match="hour"):
        Heatmap("h", "H", Unit.COUNT, points(1, start=late))
    with pytest.raises(ValueError, match="step apart"):
        Heatmap("h", "H", Unit.COUNT, points(1, 2, step=timedelta(hours=2)))


@pytest.mark.parametrize("bad", ["javascript:alert(1)", "//evil.example.org", "x"])
def test_a_status_link_is_a_path_or_https(bad: str) -> None:
    with pytest.raises(ValueError, match="href"):
        StatusTile("worker", "Worker", Status.OK, "Fine", href=bad)


# The payload for the browser


def test_the_payload_keeps_gaps_and_counts_time_in_milliseconds() -> None:
    payload = chart(ChartSeries("email", points(1, None, 3))).payload()
    first = int(START.timestamp() * 1000)
    assert payload["times"] == [first, first + 300_000, first + 600_000]
    assert payload["step"] == 300_000
    assert payload["kind"] == "line"
    assert payload["yLabel"] == "Tasks"
    assert payload["series"] == [
        {
            "label": "email",
            "values": [1, None, 3],
            "texts": ["1", "No data", "3"],
            "incomplete": [False, False, False],
        }
    ]


def test_times_in_another_zone_are_shown_in_utc() -> None:
    east = timezone(timedelta(hours=5))
    made = chart(ChartSeries("a", points(1, start=START.astimezone(east))))
    assert made.payload()["timeTexts"] == ["2026-12-01 10:00 UTC"]


def test_daily_points_show_the_date_only() -> None:
    day = timedelta(days=1)
    midnight = START.replace(hour=0)
    made = chart(ChartSeries("a", points(1, 2, start=midnight, step=day)), step=day)
    assert made.payload()["timeTexts"] == ["2026-12-01", "2026-12-02"]


@pytest.mark.parametrize(
    ("unit", "largest", "value", "suffix", "text"),
    [
        (Unit.SECONDS, 0.25, 250, " ms", "250 ms"),
        (Unit.SECONDS, 0, 0, " s", "0 s"),
        (Unit.SECONDS, 90, 90, " s", "90 s"),
        (Unit.SECONDS, 600, 10, " min", "10 min"),
        (Unit.SECONDS, 10800, 3, " h", "3 h"),
        (Unit.SECONDS, 259200, 3, " d", "3 d"),
        (Unit.BYTES, 512, 512, " B", "512 B"),
        (Unit.BYTES, 1500, 1.5, " KB", "1.5 KB"),
        (Unit.BYTES, 2_500_000, 2.5, " MB", "2.5 MB"),
        (Unit.BYTES, 4_200_000_000, 4.2, " GB", "4.2 GB"),
        (Unit.BYTES, 3_000_000_000_000, 3, " TB", "3 TB"),
        (Unit.PERCENT, 42.5, 42.5, "%", "42.5%"),
        (Unit.COUNT, 12345, 12345, "", "12,345"),
        (Unit.COUNT, 2.3333333, 2.333333333, "", "2.33"),
    ],
)
def test_the_display_unit_comes_from_the_largest_value(
    unit: Unit, largest: float, value: float, suffix: str, text: str
) -> None:
    payload = chart(ChartSeries("a", points(largest)), unit=unit).payload()
    assert payload["suffix"] == suffix
    assert payload["series"][0]["values"][0] == pytest.approx(value, rel=1e-6)
    assert payload["series"][0]["texts"] == [text]


def test_one_chart_uses_one_unit_and_a_small_value_is_not_zero() -> None:
    made = chart(ChartSeries("a", points(1_000, 5e9, 0)), unit=Unit.BYTES)
    assert made.payload()["series"][0]["texts"] == ["<0.01 GB", "5 GB", "0 GB"]


def test_the_threshold_counts_for_the_unit_and_is_in_the_payload() -> None:
    made = chart(
        ChartSeries("a", points(0.5)), unit=Unit.SECONDS, threshold=Threshold(3, "Slow")
    )
    payload = made.payload()
    assert payload["series"][0]["texts"] == ["0.5 s"]
    assert payload["threshold"] == {"value": 3, "label": "Slow: 3 s"}


def test_markers_outside_the_chart_are_left_out() -> None:
    made = chart(
        ChartSeries("a", points(1, 2)),
        markers=(
            Marker(START - STEP, "before"),
            Marker(START + 1.5 * STEP, "v2"),
            Marker(START, "v1"),
            Marker(START + 3 * STEP, "after"),
        ),
    )
    assert [marker["label"] for marker in made.payload()["markers"]] == ["v1", "v2"]
    assert not any("before" in line or "after" in line for line in made.summary)


def test_the_payload_is_json() -> None:
    made = chart(threshold=Threshold(2, "Limit"), markers=(Marker(START, "v1"),))
    assert json.loads(json.dumps(made.payload())) == made.payload()


# Text


def test_the_summary_says_what_the_line_shows() -> None:
    values = (
        *points(5, 40, None, 3, 12),
        Point(START + 5 * STEP, 7, incomplete=True),
        Point(START + 6 * STEP, None),
    )
    made = chart(
        ChartSeries("email", values),
        threshold=Threshold(30, "Limit"),
        markers=(Marker(START, "Deploy v1.2.0"),),
    )
    assert made.summary == (
        "email: latest 7 at 2026-12-01 10:25 UTC. Lowest 3, highest 40. "
        "2 points have no data. 1 point is incomplete.",
        "Limit: 30.",
        "Deploy v1.2.0: 2026-12-01 10:00 UTC.",
    )


def test_the_summary_of_a_series_with_no_data_says_so() -> None:
    made = chart(ChartSeries("a", points(1)), ChartSeries("b", points(None)))
    assert made.summary[1] == "b: no data."


def test_the_table_has_every_value_newest_first() -> None:
    made = chart(
        ChartSeries("a", points(1, None)),
        ChartSeries("b", (Point(START, 2, incomplete=True), Point(START + STEP, 3))),
    )
    assert made.headers == ("Time (UTC)", "a", "b")
    assert [(row.head, row.cells) for row in made.rows] == [
        ("2026-12-01 10:05 UTC", ("No data", "3")),
        ("2026-12-01 10:00 UTC", ("1", "2 (incomplete)")),
    ]


def test_states() -> None:
    assert chart().message == ""
    assert chart(ChartSeries("a", ())).message == "No data yet"
    assert chart(ChartSeries("a", points(None, None))).message == "No data yet"
    assert chart(available=False).message == "unavailable"
    assert RankingChart("r", "R", Unit.COUNT, "Tasks", ()).message == "No data yet"
    assert Timeline("t", "T", ()).message == "No data yet"
    assert Heatmap("h", "H", Unit.COUNT, ()).message == "No data yet"
    tile = NumberTile("n", "N", Unit.COUNT, None, 3, "the day before")
    assert tile.message == "No data yet"
    meter = Meter("m", "M", Unit.COUNT, None, 3, Status.UNAVAILABLE)
    assert meter.message == "No data yet"


def test_a_unit_of_the_store_needs_no_cast() -> None:
    """mypy checks the argument's type here, and the test its text."""
    tile = NumberTile("n", "N", MetricUnit.BYTES, 1500, None, "the day before")
    assert tile.value_text == "1.5 KB"


# Ranking


def test_a_ranking_is_sorted_highest_first() -> None:
    made = RankingChart(
        "slow",
        "Slowest",
        Unit.SECONDS,
        "Time",
        [RankingRow("a", 1), RankingRow("b", 3), RankingRow("c", 3)],
    )
    payload = made.payload()
    assert payload["labels"] == ["b", "c", "a"]
    assert payload["values"] == [3, 3, 1]
    assert payload["texts"] == ["3 s", "3 s", "1 s"]
    assert payload["kind"] == "ranking"
    assert made.summary == ("3 rows. Highest: b, 3 s. Lowest: a, 1 s.",)
    assert next((row.head, row.cells) for row in made.rows) == ("b", ("3 s",))


# Number


@pytest.mark.parametrize(
    ("unit", "value", "previous", "text"),
    [
        (Unit.COUNT, 56, 50, "Up 12% from 50 in the day before"),
        (Unit.COUNT, 25, 50, "Down 50% from 50 in the day before"),
        (Unit.COUNT, 50, 50, "No change from 50 in the day before"),
        (Unit.COUNT, 5, 0, "Up from 0 in the day before"),
        (Unit.COUNT, 10001, 10000, "Up less than 1% from 10,000 in the day before"),
        (Unit.PERCENT, 43, 40, "Up 3 points from 40% in the day before"),
        (Unit.PERCENT, 41, 40, "Up 1 point from 40% in the day before"),
        (Unit.SECONDS, 1.5, 0.75, "Up 100% from 750 ms in the day before"),
        (Unit.COUNT, 5, None, "Nothing to compare with in the day before"),
    ],
)
def test_the_change_is_in_words(
    unit: Unit, value: float, previous: float | None, text: str
) -> None:
    tile = NumberTile("n", "N", unit, value, previous, "the day before")
    assert tile.change_text == text


def test_a_sparkline_has_a_payload_a_summary_and_a_table() -> None:
    tile = NumberTile(
        "n", "Emails", Unit.COUNT, 3, 1, "the day before", points(1, None, 3), STEP
    )
    assert tile.value_text == "3"
    payload = tile.payload()
    assert payload["kind"] == "sparkline"
    assert payload["series"][0]["values"] == [1, None, 3]
    assert tile.summary[0].startswith("Emails: latest 3 at")
    assert len(tile.rows) == 3
    assert not NumberTile("n", "N", Unit.COUNT, 3, 1, "the day before").has_plot
    no_values = points(None, None)
    assert not NumberTile(
        "n", "N", Unit.COUNT, 3, 1, "the day before", no_values, STEP
    ).has_plot


# Status, meter, heatmap, timeline


def test_every_status_has_its_word() -> None:
    assert {status.value: status.word for status in Status} == {
        "ok": "OK",
        "warning": "Warning",
        "problem": "Problem",
        "unavailable": "Unavailable",
        "off": "Off",
        "quiet": "No recent calls",
    }


def test_a_meter_shows_its_share_of_the_limit() -> None:
    meter = Meter("disk", "Disk", Unit.BYTES, 4.2e9, 10e9, Status.OK)
    assert meter.text == "42% used: 4.2 GB of 10 GB"
    assert meter.bar_width == "42%"
    over = Meter("disk", "Disk", Unit.BYTES, 15e9, 10e9, Status.PROBLEM)
    assert over.text == "150% used: 15 GB of 10 GB"
    assert over.bar_width == "100%"
    small = Meter("disk", "Disk", Unit.BYTES, 1e3, 10e9, Status.OK)
    assert small.text == "<0.01% used: <0.01 GB of 10 GB"


def test_a_heatmap_has_a_row_for_each_utc_day_and_a_cell_for_each_hour() -> None:
    start = datetime(2026, 12, 1, 22, tzinfo=UTC)
    values = (0, None, 5, 100)
    made = Heatmap(
        "h", "H", Unit.COUNT, points(*values, start=start, step=timedelta(hours=1))
    )
    assert [day.text for day in made.days] == ["2026-12-01", "2026-12-02"]
    first, second = made.days
    assert len(first.cells) == len(second.cells) == 24
    assert [cell.level for cell in first.cells[:22]] == ["outside"] * 22
    assert [cell.level for cell in first.cells[22:]] == ["zero", "gap"]
    assert [cell.level for cell in second.cells[:3]] == ["1", "4", "outside"]
    assert first.cells[23].title == "2026-12-01 23:00 UTC: No data"
    assert second.cells[1].title == "2026-12-02 01:00 UTC: 100"
    assert len(made.headers) == 25
    assert made.rows[0].head == "2026-12-02"
    assert made.rows[0].cells[:3] == ("5", "100", "")
    assert made.summary == (
        "Highest 100 at 2026-12-02 01:00 UTC. Lowest 0 at 2026-12-01 22:00 UTC. "
        "1 hour has no data.",
    )


@pytest.mark.parametrize(
    ("unit", "value", "text"),
    [
        (Unit.SECONDS, 12.5, "12.5 s"),
        (Unit.SECONDS, 0.004, "4 ms"),
        (Unit.COUNT, 0, "0"),
    ],
)
def test_one_number_as_the_charts_write_it(unit: Unit, value: float, text: str) -> None:
    assert value_text(unit, value) == text


DAY = timedelta(days=1)
MIDNIGHT = datetime(2026, 12, 1, tzinfo=UTC)


def days(*values: float | None, start: datetime = MIDNIGHT) -> tuple[Point, ...]:
    return points(*values, start=start, step=DAY)


def by_day(**rows: tuple[Point, ...]) -> CategoryHeatmap:
    series = [ChartSeries(label, found) for label, found in rows.items()]
    return CategoryHeatmap("c", "C", Unit.COUNT, "Task", series)


def test_a_category_heatmap_has_a_row_for_each_label_and_a_cell_for_each_day() -> None:
    made = by_day(first=days(0, None, 100), second=days(5, None, 0))

    assert made.days == ("12-01", "12-02", "12-03")
    assert [line.text for line in made.lines] == ["first", "second"]
    first, second = made.lines
    assert [cell.level for cell in first.cells] == ["zero", "gap", "4"]
    # Every row has the same scale.
    assert [cell.level for cell in second.cells] == ["1", "gap", "zero"]
    assert first.cells[1].title == "first, 2026-12-02: No data"
    assert first.cells[2].title == "first, 2026-12-03: 100"
    assert made.headers == ("Task", "2026-12-01", "2026-12-02", "2026-12-03")
    assert [(row.head, row.cells) for row in made.rows] == [
        ("first", ("0", "No data", "100")),
        ("second", ("5", "No data", "0")),
    ]
    assert made.summary == (
        "Highest 100: first, 2026-12-03.",
        "first: 100 in all.",
        "second: 5 in all.",
        "1 day has no data.",
    )
    assert [cell.text for cell in made.legend] == [
        "No data",
        "0",
        "up to 25",
        "up to 50",
        "up to 75",
        "up to 100",
    ]


@pytest.mark.parametrize(
    ("highest", "levels"),
    [
        (1, ["4: up to 1"]),
        (2, ["2: up to 1", "4: up to 2"]),
        (3, ["2: up to 1", "3: up to 2", "4: up to 3"]),
        (6, ["1: up to 1", "2: up to 3", "3: up to 4", "4: up to 6"]),
        (8, ["1: up to 2", "2: up to 4", "3: up to 6", "4: up to 8"]),
    ],
)
def test_the_key_of_whole_numbers_has_whole_numbers(
    highest: int, levels: list[str]
) -> None:
    """A count is never 0.75, and a level that no count has is left out."""
    made = by_day(first=days(*range(highest + 1)))

    key = [cell for cell in made.legend if cell.level.isdigit()]
    assert [f"{cell.level}: {cell.text}" for cell in key] == levels
    # Each cell has a level of the key, and no more than the key says.
    limits = {cell.level: int(cell.text.removeprefix("up to ")) for cell in key}
    for value, cell in enumerate(made.lines[0].cells[1:], start=1):
        assert value <= limits[cell.level]


def test_the_key_of_other_numbers_keeps_its_fractions() -> None:
    parts = by_day(first=days(0.5, 3))
    assert [cell.text for cell in parts.legend][2:] == [
        "up to 0.75",
        "up to 1.5",
        "up to 2.25",
        "up to 3",
    ]
    seconds = CategoryHeatmap(
        "c", "C", Unit.SECONDS, "Task", [ChartSeries("a", days(1, 3))]
    )
    assert seconds.legend[2].text == "up to 0.75 s"


def test_a_category_heatmap_without_rows_or_numbers_says_so() -> None:
    assert by_day().message == "No data yet"
    assert by_day(first=days(None, None)).message == "No data yet"
    assert by_day(first=days(0)).message == ""
    assert (
        CategoryHeatmap("c", "C", Unit.COUNT, "Task", (), available=False).message
        == "unavailable"
    )


def test_a_category_heatmap_refuses_days_that_do_not_match() -> None:
    with pytest.raises(ValueError, match="same times"):
        by_day(first=days(1, 2), second=days(1, 2, 3))
    with pytest.raises(ValueError, match="one step apart"):
        by_day(first=(*days(1), *days(1, start=MIDNIGHT + 2 * DAY)))
    with pytest.raises(ValueError, match="midnight"):
        by_day(first=points(1, step=DAY))
    with pytest.raises(ValueError, match="label of its own"):
        CategoryHeatmap("c", "C", Unit.COUNT, "Task", [ChartSeries("a", days(1))] * 2)


def test_a_timeline_is_newest_first() -> None:
    made = Timeline(
        "t",
        "T",
        [TimelineEvent(START, "old"), TimelineEvent(START + STEP, "new", "Release")],
    )
    assert [event.text for event in made.events] == ["new", "old"]
    assert made.events[0].time_text == "2026-12-01 10:05 UTC"


def test_an_event_of_a_whole_day_has_no_time() -> None:
    [event] = Timeline(
        "t", "T", [TimelineEvent(MIDNIGHT, "Made up", whole_day=True)]
    ).events
    assert event.time_text == "2026-12-01"
    assert event.machine_time == "2026-12-01"
