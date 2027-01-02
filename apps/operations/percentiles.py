"""A chart line of a percentile, from counts by response time (#820, OD30)."""

from collections.abc import Callable, Mapping, Sequence
from typing import TYPE_CHECKING

from apps.charts.components import ChartSeries, Point
from config import response_times

if TYPE_CHECKING:
    from apps.operations.services import Series


def percentile_line(
    label: str,
    found: "Sequence[Series]",
    share: float,
    work_out: Callable[
        [Mapping[str, float], float], float | None
    ] = response_times.percentile,
) -> ChartSeries:
    """One line from the series of every range of ``response_times``.

    A series is named by its range, or by a group and its range, as in
    ``app.to_50ms``. The numbers are the counts of the whole step.
    """
    # Every range of a step is stored together. Only made-up history may
    # lack some, and then the newest step can be missing from one.
    steps = zip(*(one.points for one in found), strict=False)
    ranges = [one.label.rpartition(".")[2] for one in found]
    return ChartSeries(
        label,
        tuple(
            Point(
                step[0].at,
                work_out(
                    {
                        name: point.value or 0
                        for name, point in zip(ranges, step, strict=True)
                    },
                    share,
                ),
                any(point.incomplete for point in step),
            )
            for step in steps
        ),
    )
