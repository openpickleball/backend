"""Taking, storing, and rolling up operations samples (#804, ADR 0165).

``take_samples`` runs every 5 minutes and stores the numbers. It names a
failed collector by its metrics and the exception's class, never the
exception's text, which can name hosts and values. ``roll_up`` runs once
a day, turns finished days into daily rows, and deletes what is past its
limit (OD13). ``read_series`` is the one read function for the charts: it
keeps gaps as gaps, and combines samples in the database.
"""

import logging
import math
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from enum import Enum
from typing import Any, Final

from celery.exceptions import SoftTimeLimitExceeded
from django.db import connection
from django.db.models import Max, Min
from django.utils import timezone

from apps.operations import registry
from apps.operations.models import DailySample, Sample
from apps.operations.registry import Cadence, Collector, Combine, Metric, Reading

logger = logging.getLogger(__name__)

# How long each table is kept (OD13), in days.
SAMPLE_DAYS: Final = 30
DAILY_SAMPLE_DAYS: Final = 397


class BadReading(ValueError):
    """A collector returned something its metrics do not allow."""


# Taking samples


def take_samples(now: datetime | None = None) -> None:
    """Run every collector that is due and store what it reads.

    A collector is due while none of its metrics has a row for the
    current 5 minutes, hour, day, or week (OD16). So a slower metric
    whose collector failed is tried again 5 minutes later. Each collector
    stands alone (OD17), except that the task's own time limit stops the
    whole run.
    """
    now = timezone.now() if now is None else now
    due = _due_collectors(now)
    for collector in due:
        try:
            _take(collector, now)
        except SoftTimeLimitExceeded:
            # An Exception subclass. Caught below, the run would go on into
            # the hard limit, which kills the worker process.
            raise
        except Exception as exc:  # One collector never stops the others.
            logger.warning(
                "Operations collector for %s failed: %s",
                ", ".join(metric.name for metric in collector.metrics),
                type(exc).__name__,
            )


def _slot(cadence: Cadence, now: datetime) -> datetime:
    return registry.floor(now, cadence.value)


def _due_collectors(now: datetime) -> list[Collector]:
    """The collectors with no row yet, with at most one query per table."""
    collectors = registry.collectors()
    cadences = {metric.cadence for metric in registry.metrics()}
    sampled = {_slot(cadence, now) for cadence in cadences if not cadence.daily}
    daily = {_slot(cadence, now).date() for cadence in cadences if cadence.daily}
    taken: set[tuple[str, datetime | date]] = set()
    if sampled:
        taken.update(
            Sample.objects.filter(at__in=sampled).values_list("metric", "at").distinct()
        )
    if daily:
        taken.update(
            DailySample.objects.filter(day__in=daily)
            .values_list("metric", "day")
            .distinct()
        )

    def is_taken(metric: Metric) -> bool:
        slot = _slot(metric.cadence, now)
        return (metric.name, slot.date() if metric.cadence.daily else slot) in taken

    return [
        collector
        for collector in collectors
        if not any(map(is_taken, collector.metrics))
    ]


def _take(collector: Collector, now: datetime) -> None:
    # Not at the top: it loads the match admin and the engine, which the
    # processes that only find this module's tasks do not need.
    from config.operations import db_check

    def read() -> list[Reading]:
        # A list, so a generator's queries run in here too.
        return list(collector.read(now))

    readings = db_check(read)() if collector.database else read()
    _store(collector, _checked(collector, readings), now)


def _checked(collector: Collector, readings: list[Reading]) -> list[Reading]:
    """The readings to store, or an error if any is not allowed."""
    metrics = {metric.name: metric for metric in collector.metrics}
    seen: set[tuple[str, str]] = set()
    kept = []
    for reading in readings:
        metric = metrics.get(reading.metric)
        if metric is None:
            raise BadReading("a metric of another collector")
        registry.check_series(reading.metric, reading.label)
        series = (reading.metric, reading.label)
        if series in seen:
            raise BadReading("two readings of one series")
        seen.add(series)
        if not math.isfinite(reading.value):
            raise BadReading("a value that is not a finite number")
        if reading.value or not metric.ranking:
            kept.append(reading)
    return kept


def _store(collector: Collector, readings: list[Reading], now: datetime) -> None:
    """Store one collector's readings together. A row already there stays."""
    totals = {m.name for m in collector.metrics if m.combine is Combine.TOTAL}
    cadence = collector.metrics[0].cadence
    slot = _slot(cadence, now)
    if cadence.daily:
        DailySample.objects.bulk_create(
            [
                DailySample(
                    metric=reading.metric,
                    label=reading.label,
                    day=slot.date(),
                    minimum=reading.value,
                    average=reading.value,
                    maximum=reading.value,
                    last=reading.value,
                    total=reading.value if reading.metric in totals else None,
                    samples=1,
                )
                for reading in readings
            ],
            ignore_conflicts=True,
        )
        return
    Sample.objects.bulk_create(
        [
            Sample(
                metric=reading.metric,
                label=reading.label,
                at=slot,
                value=reading.value,
            )
            for reading in readings
        ],
        ignore_conflicts=True,
    )


# Rolling up finished days


def _midnight(day: date) -> datetime:
    return datetime.combine(day, time(), tzinfo=UTC)


def roll_up(now: datetime | None = None) -> None:
    """Turn each finished UTC day into daily rows, then delete old rows.

    Days are rolled up oldest first, from the last one done (again, so a
    late sample counts), and an error stops the run before anything is
    deleted. So no sample is deleted before its day has its daily rows,
    and the next run catches up.
    """
    today = (timezone.now() if now is None else now).astimezone(UTC).date()
    for day in _days_to_roll_up(today):
        roll_up_day(day)
    Sample.objects.filter(
        at__lt=_midnight(today - timedelta(days=SAMPLE_DAYS))
    ).delete()
    DailySample.objects.filter(
        day__lt=today - timedelta(days=DAILY_SAMPLE_DAYS)
    ).delete()


def _sampled_names() -> list[str]:
    """The metrics whose daily rows only the roll-up writes."""
    return [m.name for m in registry.metrics() if not m.cadence.daily]


def _days_to_roll_up(today: date) -> list[date]:
    oldest: datetime | None = Sample.objects.aggregate(at=Min("at"))["at"]
    if oldest is None:
        return []
    start = oldest.astimezone(UTC).date()
    # Daily and weekly metrics store their own daily rows during the day,
    # so those rows do not say that a day was rolled up.
    last: date | None = DailySample.objects.filter(
        metric__in=_sampled_names(), day__lt=today
    ).aggregate(day=Max("day"))["day"]
    if last is not None:
        start = max(start, last)
    return [start + timedelta(days=n) for n in range((today - start).days)]


def roll_up_day(day: date) -> None:
    """Write one day's daily rows from its samples, in one statement.

    It takes every stored series, also one that has since left the
    registry, since the daily delete takes its samples too.
    """
    totals = [m.name for m in registry.metrics() if m.combine is Combine.TOTAL]
    with connection.cursor() as cursor:
        cursor.execute(
            """
            INSERT INTO operations_dailysample
                (metric, label, day, minimum, average, maximum, last, total,
                 samples)
            SELECT metric, label, %(day)s, min(value), avg(value), max(value),
                   (array_agg(value ORDER BY at DESC))[1],
                   CASE WHEN metric = ANY(%(totals)s) THEN sum(value) END,
                   count(*)
            FROM operations_sample
            WHERE at >= %(start)s AND at < %(end)s
            GROUP BY metric, label
            ON CONFLICT (metric, label, day) DO UPDATE SET
                minimum = EXCLUDED.minimum,
                average = EXCLUDED.average,
                maximum = EXCLUDED.maximum,
                last = EXCLUDED.last,
                total = EXCLUDED.total,
                samples = EXCLUDED.samples
            """,
            {
                "day": day,
                "totals": totals,
                "start": _midnight(day),
                "end": _midnight(day + timedelta(days=1)),
            },
        )


# Reading series


class TimeRange(Enum):
    """What a chart may show: how far back, and in which steps (OD29)."""

    DAY = ("24h", timedelta(hours=24), timedelta(minutes=5))
    WEEK = ("7d", timedelta(days=7), timedelta(hours=1))
    MONTH = ("30d", timedelta(days=30), timedelta(hours=4))
    YEAR = ("13m", timedelta(days=DAILY_SAMPLE_DAYS), timedelta(days=1))

    def __init__(self, slug: str, length: timedelta, step: timedelta) -> None:
        self.slug = slug
        self.length = length
        self.step = step


@dataclass(frozen=True, slots=True)
class Point:
    """One step of a series. A ``value`` of None is a gap, never zero."""

    at: datetime
    value: float | None
    # It holds under half of the samples due in it so far (OD24).
    incomplete: bool


@dataclass(frozen=True, slots=True)
class Series:
    metric: Metric
    label: str
    step: timedelta
    points: tuple[Point, ...]

    @property
    def has_data(self) -> bool:
        return any(point.value is not None for point in self.points)


@dataclass(frozen=True, slots=True)
class _Slot:
    """What the rows of one step combine to, in each of the four ways."""

    total: float | None
    average: float
    last: float
    highest: float
    samples: int

    def value(self, combine: Combine) -> float | None:
        match combine:
            case Combine.TOTAL:
                return self.total
            case Combine.AVERAGE:
                return self.average
            case Combine.LAST:
                return self.last
            case Combine.HIGHEST:
                return self.highest


type _Slots = dict[tuple[str, str, datetime], _Slot]

_ONE_DAY: Final = timedelta(days=1)

_SAMPLE_SLOTS: Final = """
    SELECT metric, label, date_bin(%(step)s, at, %(epoch)s) AS slot,
           sum(value), avg(value), (array_agg(value ORDER BY at DESC))[1],
           max(value), count(*)
    FROM operations_sample
    WHERE metric = ANY(%(metrics)s) AND label = ANY(%(labels)s)
      AND at >= %(start)s AND at < %(end)s
    GROUP BY metric, label, slot
"""
_DAILY_SLOTS: Final = """
    SELECT metric, label,
           date_bin(%(step)s, day::timestamp AT TIME ZONE 'UTC', %(epoch)s) AS slot,
           sum(total), sum(average * samples) / sum(samples),
           (array_agg(last ORDER BY day DESC))[1], max(maximum), sum(samples)
    FROM operations_dailysample
    WHERE metric = ANY(%(metrics)s) AND label = ANY(%(labels)s)
      AND day >= %(start)s AND day < %(end)s
    GROUP BY metric, label, slot
"""


def read_series(
    names: Iterable[str], time_range: TimeRange, *, end: datetime | None = None
) -> dict[str, tuple[Series, ...]]:
    """Each metric's series over ``time_range``, one for each label.

    A label with nothing stored is there too, with only gaps. ``end`` in
    the past reads an earlier period. The step still being filled is left
    out while it has no row, since that is not yet a gap. So is yesterday
    in a year of a sampled metric, until the daily roll-up has run: such a
    year ends yesterday, or the day before until then. After the roll-up, a
    series with no row for yesterday had no samples, and has a gap.

    The roll-up writes nothing for a day on which the whole sampler was
    down, so that day shows as a gap only from the next day on. Until then
    the age of the newest sample warns about it (OD25).
    """
    now = timezone.now()
    end = now if end is None else min(end, now)
    metrics = [registry.get_metric(name) for name in dict.fromkeys(names)]
    by_step: dict[timedelta, list[Metric]] = {}
    for metric in metrics:
        step = max(time_range.step, metric.cadence.value)
        by_step.setdefault(step, []).append(metric)
    found: dict[str, tuple[Series, ...]] = {}
    for step, group in by_step.items():
        last = registry.floor(end, step)
        count = max(1, time_range.length // step)
        times = [last - n * step for n in reversed(range(count))]
        slots = _read_slots(group, step, times[0], last + step)
        # The steps that may still get their first row. Only a sampled metric
        # waits for the roll-up.
        current = {registry.floor(now, step)}
        from_roll_up = current
        if step >= _ONE_DAY and any(not m.cadence.daily for m in group):
            from_roll_up = current | _day_to_roll_up(now)
        for metric in group:
            waiting = current if metric.cadence.daily else from_roll_up
            found[metric.name] = tuple(
                _series(metric, label, step, times, slots, now, waiting)
                for label in metric.labels
            )
    return {metric.name: found[metric.name] for metric in metrics}


def _read_slots(
    metrics: list[Metric], step: timedelta, start: datetime, end: datetime
) -> _Slots:
    """The stored steps of ``metrics`` from ``start`` until ``end``."""
    daily = step >= _ONE_DAY
    params: dict[str, Any] = {
        "step": step,
        "epoch": registry.EPOCH,
        "metrics": [metric.name for metric in metrics],
        "labels": sorted({label for metric in metrics for label in metric.labels}),
        "start": start.date() if daily else start,
        "end": end.date() if daily else end,
    }
    with connection.cursor() as cursor:
        cursor.execute(_DAILY_SLOTS if daily else _SAMPLE_SLOTS, params)
        return {
            (metric, label, at): _Slot(total, average, last, highest, samples)
            for metric, label, at, total, average, last, highest, samples in cursor
        }


def _day_to_roll_up(now: datetime) -> set[datetime]:
    """Yesterday, while the roll-up has not written its daily rows yet.

    Any sampled metric's row says that it has, not only the ones asked for.
    """
    yesterday = registry.floor(now, _ONE_DAY) - _ONE_DAY
    rolled_up = DailySample.objects.filter(
        metric__in=_sampled_names(), day=yesterday.date()
    ).exists()
    return set() if rolled_up else {yesterday}


def _samples_due(metric: Metric, at: datetime, step: timedelta, now: datetime) -> float:
    """How many samples the step from ``at`` should hold by ``now``.

    A step still being filled holds only those whose time has passed. The
    sample of ``now`` itself may not be taken yet, so it does not count.
    """
    until = min(at + step, _slot(metric.cadence, now))
    return (until - at) / metric.cadence.value


def _series(
    metric: Metric,
    label: str,
    step: timedelta,
    times: list[datetime],
    slots: _Slots,
    now: datetime,
    waiting: set[datetime],
) -> Series:
    points = []
    for at in times:
        slot = slots.get((metric.name, label, at))
        if slot is None:
            if at not in waiting:
                points.append(Point(at=at, value=None, incomplete=False))
            continue
        points.append(
            Point(
                at=at,
                value=slot.value(metric.combine),
                incomplete=not metric.ranking
                and slot.samples < _samples_due(metric, at, step, now) / 2,
            )
        )
    return Series(metric=metric, label=label, step=step, points=tuple(points))


def last_sample_at() -> datetime | None:
    """The time of the newest sample, to warn about old data (OD25).

    It is the start of the sample's 5 minutes, not when it was taken. So it
    is 3 to 8 minutes old when all is well.
    """
    latest: datetime | None = Sample.objects.aggregate(at=Max("at"))["at"]
    return latest
