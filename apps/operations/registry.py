"""Which numbers OPEN measures about itself (#804, ADR 0165).

A metric is one named measurement, and a series is one metric with one of
its labels. Only a registered series can be stored (OD2). A panel adds a
metric by registering it with the collector that reads it
(``apps.operations.collectors``): the task, the storage, the read
function, and the development seed then handle it with no change.

This module imports no model, so any process loads it cheaply.
"""

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import Enum, StrEnum
from typing import Final

# Who may see a metric (OD26), besides one admin permission such as
# "matches.view_match".
ALL_STAFF: Final = "all_staff"
SUPERUSERS: Final = "superusers"

NAME_PATTERN: Final = r"^[a-z][a-z0-9_]*$"
NAME_MAX_LENGTH: Final = 63
LABEL_PATTERN: Final = r"^[A-Za-z0-9_.-]*$"
LABEL_MAX_LENGTH: Final = 100
_PERMISSION_PATTERN: Final = r"^[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*$"

# Times are rounded down in steps from here. It is a Monday at midnight,
# so hours, days, and weeks begin where they do in UTC.
EPOCH: Final = datetime(2001, 1, 1, tzinfo=UTC)


class Cadence(Enum):
    """How often a metric is sampled."""

    FIVE_MINUTES = timedelta(minutes=5)
    HOUR = timedelta(hours=1)
    DAY = timedelta(days=1)
    WEEK = timedelta(days=7)

    @property
    def daily(self) -> bool:
        """Stored straight in the daily rows, never as a sample (OD16)."""
        return self in (Cadence.DAY, Cadence.WEEK)


class Combine(StrEnum):
    """How the samples of a longer step become one value (OD29)."""

    TOTAL = "total"
    AVERAGE = "average"
    LAST = "last"
    HIGHEST = "highest"


class Unit(StrEnum):
    COUNT = "count"
    SECONDS = "seconds"
    BYTES = "bytes"
    PERCENT = "percent"


@dataclass(frozen=True, slots=True)
class Metric:
    name: str
    title: str
    unit: Unit
    cadence: Cadence
    combine: Combine
    # ALL_STAFF, SUPERUSERS, or one admin permission. No default (OD26).
    seen_by: str
    # A usual value. Only the development seed reads it.
    typical: float
    labels: tuple[str, ...] = ("",)
    # Stores no zeros, so a missing row is not a gap (OD21).
    ranking: bool = False
    # The number of a step is complete only when the step ends, as a count
    # is. It is stored after that, at the time of its step (OD22). A daily one
    # reads a table that keeps its rows, so its first run fills the history.
    finished: bool = False


@dataclass(frozen=True, slots=True)
class Reading:
    """One number a collector read, before it is stored."""

    metric: str
    value: float
    label: str = ""


# Gets the time of the run, or the start of the step for finished metrics.
type Read = Callable[[datetime], Iterable[Reading]]


@dataclass(frozen=True, slots=True)
class Collector:
    """A function that reads one or more metrics of one cadence.

    ``database`` True runs it in a transaction with a statement timeout.
    False opens none, for a function that waits on another service.
    """

    metrics: tuple[Metric, ...]
    read: Read
    database: bool

    @property
    def finished(self) -> bool:
        return self.metrics[0].finished


class UnknownSeries(ValueError):
    """A metric or label outside the registry. Never quotes it."""

    def __init__(self) -> None:
        super().__init__("This metric or label is not in the registry.")


_collectors: list[Collector] = []


def _matches(pattern: str, text: str, max_length: int) -> bool:
    # fullmatch, since "$" alone would let a final newline through.
    return len(text) <= max_length and re.fullmatch(pattern, text) is not None


def _check_metric(metric: Metric) -> None:
    if not _matches(NAME_PATTERN, metric.name, NAME_MAX_LENGTH):
        raise ValueError(f"Bad metric name: {metric.name!r}")
    if not metric.labels:
        raise ValueError(f"{metric.name} has no label; use one empty label.")
    if len(set(metric.labels)) != len(metric.labels):
        raise ValueError(f"{metric.name} lists a label twice.")
    for label in metric.labels:
        if not _matches(LABEL_PATTERN, label, LABEL_MAX_LENGTH):
            raise ValueError(f"{metric.name} has a bad label: {label!r}")
    if metric.seen_by not in (ALL_STAFF, SUPERUSERS) and not re.fullmatch(
        _PERMISSION_PATTERN, metric.seen_by
    ):
        raise ValueError(f"{metric.name} must say who may see it.")
    if metric.finished and metric.cadence is Cadence.WEEK:
        raise ValueError(f"{metric.name} is weekly, so it cannot be finished.")


def collector(*metrics: Metric, database: bool = True) -> Callable[[Read], Read]:
    """Register the decorated function as the one that reads ``metrics``."""
    if not metrics:
        raise ValueError("A collector needs at least one metric.")
    for metric in metrics:
        _check_metric(metric)
    names = [metric.name for metric in metrics]
    taken = {metric.name for found in _collectors for metric in found.metrics}
    if len(set(names)) != len(names) or taken.intersection(names):
        raise ValueError(f"A metric is registered twice: {', '.join(names)}")
    if len({metric.cadence for metric in metrics}) > 1:
        raise ValueError(f"One collector has one cadence: {', '.join(names)}")

    if len({metric.finished for metric in metrics}) > 1:
        raise ValueError(f"Not all are finished metrics: {', '.join(names)}")

    def register(read: Read) -> Read:
        _collectors.append(Collector(metrics=metrics, read=read, database=database))
        return read

    return register


def collectors() -> tuple[Collector, ...]:
    return tuple(_collectors)


def metrics() -> tuple[Metric, ...]:
    """Every metric, in the order they were registered."""
    return tuple(metric for found in _collectors for metric in found.metrics)


def get_metric(name: str) -> Metric:
    for metric in metrics():
        if metric.name == name:
            return metric
    raise UnknownSeries


def check_series(name: str, label: str) -> Metric:
    """The metric, or ``UnknownSeries`` when the series is not registered."""
    metric = get_metric(name)
    if label not in metric.labels:
        raise UnknownSeries
    return metric


def floor(at: datetime, step: timedelta) -> datetime:
    """``at`` rounded down to a whole ``step``, in UTC."""
    return EPOCH + (at - EPOCH) // step * step
