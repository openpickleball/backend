"""A unit, status, or kind from another enum means the same (#805).

``apps.operations`` has a ``Unit`` of its own with the same values. A chart
of its seconds must show seconds, and a word that is no unit is a mistake.
"""

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from apps.charts.components import (
    ChartKind,
    ChartSeries,
    Heatmap,
    Meter,
    NumberTile,
    Point,
    RankingChart,
    RankingRow,
    Status,
    StatusTile,
    TimeChart,
    Unit,
)
from apps.operations.registry import Unit as MetricUnit

HOUR = timedelta(hours=1)
POINTS = (Point(datetime(2026, 12, 1, 10, tzinfo=UTC), 20),)


def with_unit(unit: Any) -> dict[str, Any]:
    """The text of the number 20 in each component that takes a unit."""
    series = [ChartSeries("a", POINTS)]
    time_chart = TimeChart("a", "A", ChartKind.LINE, unit, "A", HOUR, series)
    ranking = RankingChart("a", "A", unit, "A", [RankingRow("a", 20)])
    return {
        "time": time_chart.rows[0].cells[0],
        "ranking": ranking.rows[0].cells[0],
        "number": NumberTile("a", "A", unit, 20, 10, "before").value_text,
        "meter": Meter("a", "A", unit, 20, 40, Status.OK).text,
        "heatmap": Heatmap("a", "A", unit, POINTS).rows[0].cells[10],
    }


@pytest.mark.parametrize("unit", list(MetricUnit))
def test_a_unit_of_the_store_means_the_same(unit: MetricUnit) -> None:
    assert with_unit(unit) == with_unit(Unit(unit.value))


def test_seconds_of_the_store_are_not_bytes() -> None:
    assert with_unit(MetricUnit.SECONDS)["time"] == "20 s"


def test_a_change_in_percent_of_the_store_is_in_points() -> None:
    unit: Any = MetricUnit.PERCENT
    tile = NumberTile("a", "A", unit, 43, 40, "the day before")
    assert tile.change_text == "Up 3 points from 40% in the day before"


@pytest.mark.parametrize(
    "build",
    [
        lambda bad: TimeChart(
            "a", "A", ChartKind.LINE, bad, "A", HOUR, [ChartSeries("a", POINTS)]
        ),
        lambda bad: RankingChart("a", "A", bad, "A", ()),
        lambda bad: NumberTile("a", "A", bad, 1, 1, "before"),
        lambda bad: Meter("a", "A", bad, 1, 2, Status.OK),
        lambda bad: Heatmap("a", "A", bad, ()),
        lambda bad: TimeChart(
            "a", "A", bad, Unit.COUNT, "A", HOUR, [ChartSeries("a", POINTS)]
        ),
        lambda bad: Meter("a", "A", Unit.COUNT, 1, 2, bad),
        lambda bad: StatusTile("a", "A", bad, "Fine"),
    ],
)
def test_a_word_that_is_not_one_is_refused(build: Any) -> None:
    with pytest.raises(ValueError, match="furlongs"):
        build("furlongs")


def test_a_plain_status_or_kind_becomes_the_real_one() -> None:
    word: Any = "warning"
    kind: Any = "bars"
    assert StatusTile("a", "A", word, "Late").status is Status.WARNING
    assert Meter("a", "A", Unit.COUNT, 1, 2, word).status is Status.WARNING
    made = TimeChart("a", "A", kind, Unit.COUNT, "A", HOUR, [ChartSeries("a", POINTS)])
    assert made.payload()["kind"] == "bars"
