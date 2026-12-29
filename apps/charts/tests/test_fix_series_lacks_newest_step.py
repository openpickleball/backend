"""One series may lack the newest step (#805).

``read_series`` leaves out the step still being filled, for each series on
its own, while it has nothing stored. So two series of one chart can
differ by that one step, just when one of the services stopped answering.
"""

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from apps.charts.components import ChartKind, ChartSeries, TimeChart, Unit
from apps.operations.registry import Cadence, Combine, Metric
from apps.operations.registry import Unit as MetricUnit
from apps.operations.services import Point, Series

START = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
STEP = timedelta(minutes=5)


def stored(label: str, *values: float | None, start: datetime = START) -> Series:
    """A made-up series, as ``read_series`` returns it."""
    metric = Metric(
        name="made_up_age",
        title="Made-up age",
        unit=MetricUnit.SECONDS,
        cadence=Cadence.FIVE_MINUTES,
        combine=Combine.HIGHEST,
        seen_by="all_staff",
        typical=1,
        labels=(label,),
    )
    points = tuple(
        Point(at=start + index * STEP, value=value, incomplete=False)
        for index, value in enumerate(values)
    )
    return Series(metric=metric, label=label, step=STEP, points=points)


def chart(*series: Series) -> TimeChart:
    fields: dict[str, Any] = {"unit": Unit.SECONDS, "step": series[0].step}
    return TimeChart(
        id="ages",
        title="Ages",
        kind=ChartKind.LINE,
        y_label="Age",
        series=[ChartSeries(one.label, one.points) for one in series],
        **fields,
    )


@pytest.mark.parametrize("short_first", [True, False])
def test_the_newest_step_is_filled_with_no_data(short_first: bool) -> None:
    short, full = stored("worker", 10, 20), stored("email", 1, 2, 3)
    made = chart(*((short, full) if short_first else (full, short)))
    payload = made.payload()
    assert len(payload["times"]) == 3
    values = {series["label"]: series["values"] for series in payload["series"]}
    assert values == {"worker": [10, 20, None], "email": [1, 2, 3]}
    worker = made.headers.index("worker") - 1
    assert made.rows[0].cells[worker] == "No data"


def test_an_empty_series_beside_one_point_is_filled() -> None:
    payload = chart(stored("worker"), stored("email", 1)).payload()
    assert [series["values"] for series in payload["series"]] == [[None], [1]]


@pytest.mark.parametrize(
    "other",
    [
        stored("email", 1),
        stored("email"),
        stored("email", 2, 3, start=START + STEP),
        stored("email", 1, 2, 3, start=START + STEP),
    ],
)
def test_any_other_difference_is_still_refused(other: Series) -> None:
    with pytest.raises(ValueError, match="same times"):
        chart(stored("worker", 1, 2, 3), other)
