"""Taking and storing operations samples (#804, ADR 0165).

``take_samples`` runs every 5 minutes, and is the only writer of
samples. It names a failed collector by its metrics and the exception's
class, never the exception's text, which can name hosts and values.
"""

import logging
import math
from datetime import date, datetime

from celery.exceptions import SoftTimeLimitExceeded
from django.utils import timezone

from apps.operations import registry
from apps.operations.models import DailySample, Sample
from apps.operations.registry import Cadence, Collector, Combine, Metric, Reading

logger = logging.getLogger(__name__)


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
