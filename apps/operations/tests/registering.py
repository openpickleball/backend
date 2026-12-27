"""Temporary metrics for tests: the registry is put back afterwards."""

from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from datetime import datetime
from typing import Any

from apps.operations import registry
from apps.operations.registry import Cadence, Combine, Metric, Reading, Unit


@contextmanager
def restored_registry(*, empty: bool = False) -> Iterator[None]:
    """Undo every registration made inside, starting from none if ``empty``."""
    before = list(registry._collectors)
    if empty:
        registry._collectors.clear()
    try:
        yield
    finally:
        registry._collectors[:] = before


def make_metric(name: str = "made_up", **changes: Any) -> Metric:
    values: dict[str, Any] = {
        "name": name,
        "title": "Made up",
        "unit": Unit.COUNT,
        "cadence": Cadence.FIVE_MINUTES,
        "combine": Combine.HIGHEST,
        "seen_by": registry.ALL_STAFF,
        "typical": 5.0,
    }
    return Metric(**(values | changes))


def register(
    *metrics: Metric,
    read: Callable[[datetime], Iterable[Reading]] | None = None,
    database: bool = True,
) -> None:
    """Register ``metrics``; by default each series reads 1."""

    def ones(now: datetime) -> Iterable[Reading]:
        return [
            Reading(metric.name, 1, label)
            for metric in metrics
            for label in metric.labels
        ]

    registry.collector(*metrics, database=database)(read or ones)
