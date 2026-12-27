"""Taking, storing, and rolling up operations samples (#804, ADR 0165).

``take_samples`` runs every 5 minutes and stores the numbers. It names a
failed collector by its metrics and the exception's class, never the
exception's text, which can name hosts and values. ``roll_up`` runs once
a day, turns finished days into daily rows, and deletes what is past its
limit (OD13).
"""

import logging
import math
from datetime import UTC, date, datetime, time, timedelta
from typing import Final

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


def _days_to_roll_up(today: date) -> list[date]:
    oldest: datetime | None = Sample.objects.aggregate(at=Min("at"))["at"]
    if oldest is None:
        return []
    start = oldest.astimezone(UTC).date()
    # Daily and weekly metrics store their own daily rows during the day,
    # so those rows do not say that a day was rolled up.
    sampled = [m.name for m in registry.metrics() if not m.cadence.daily]
    last: date | None = DailySample.objects.filter(
        metric__in=sampled, day__lt=today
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
