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
from dataclasses import dataclass, replace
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
from apps.operations.thresholds import SECURITY_SPIKE_HOURS

logger = logging.getLogger(__name__)

# How long each table is kept (OD13), in days.
SAMPLE_DAYS: Final = 30
DAILY_SAMPLE_DAYS: Final = 397
# The usual range of an hour of the day comes from this many days, and is known
# once that hour has a sample on at least ``USUAL_LEAST_DAYS`` of them (#816).
USUAL_DAYS: Final = 28
USUAL_LEAST_DAYS: Final = 10


_ONE_DAY: Final = timedelta(days=1)

# How far back a finished step is still read (OD22): the counters in Valkey
# are kept as long (OD18).
FINISHED_FOR: Final = timedelta(hours=6)
# A finished day is counted this long after it ended (#814). A row gets its time
# before its transaction commits, and a task may run for 30 minutes.
SETTLED_AFTER: Final = timedelta(hours=1)
# A finished step is stored by the next run of the task, 3 minutes after it
# ended, or 8 when that run is missed. After this it is a gap.
STORED_WITHIN: Final = timedelta(minutes=10)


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

    A collector of finished metrics is asked for each step that has ended
    in the last hours and has no row, oldest first (OD22). A daily one is
    asked for each such day that daily rows are kept for. An error stops it
    there, and what it stored before stays.
    """
    now = timezone.now() if now is None else now
    due = [(collector, [now]) for collector in _due_collectors(now)]
    due += _finished_steps(now)
    for collector, times in due:
        try:
            for at in times:
                _take(collector, at)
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
    collectors = [one for one in registry.collectors() if not one.finished]
    cadences = {one.metrics[0].cadence for one in collectors}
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


def first_known_step(now: datetime, step: timedelta) -> datetime:
    """The oldest step that the counters still hold from its start. What is
    left of an older one would look like a whole step with less in it."""
    since = now - FINISHED_FOR
    at = registry.floor(since, step)
    return at if at == since else at + step


def last_settled_day(now: datetime) -> datetime:
    """The start of the newest UTC day whose rows are all there to count."""
    return registry.floor(now - SETTLED_AFTER, _ONE_DAY) - _ONE_DAY


def _finished_steps(now: datetime) -> list[tuple[Collector, list[datetime]]]:
    """Each collector of finished metrics with its steps that have no row, with
    at most one query per table. A step that nothing was counted in is asked
    for again."""
    collectors = [one for one in registry.collectors() if one.finished]
    stored = _stored_steps(collectors, now)
    found = []
    for one in collectors:
        cadence = one.metrics[0].cadence
        step = cadence.value
        if cadence.daily:
            first = _first_kept_day(now)
            end = last_settled_day(now) + step
        else:
            first = first_known_step(now, step)
            end = registry.floor(now, step)
        missing = [
            at
            for at in (first + n * step for n in range((end - first) // step))
            if not any((metric.name, at) in stored for metric in one.metrics)
        ]
        if missing:
            found.append((one, missing))
    return found


def _first_kept_day(now: datetime) -> datetime:
    """The oldest day that the roll-up of ``now`` leaves in the daily rows."""
    return registry.floor(now, _ONE_DAY) - DAILY_SAMPLE_DAYS * _ONE_DAY


def _stored_steps(
    collectors: list[Collector], now: datetime
) -> set[tuple[str, datetime]]:
    """The steps of finished metrics that have a row."""
    names: dict[bool, list[str]] = {True: [], False: []}
    for one in collectors:
        for metric in one.metrics:
            names[metric.cadence.daily].append(metric.name)
    stored: set[tuple[str, datetime]] = set()
    if names[False]:
        stored.update(
            Sample.objects.filter(
                metric__in=names[False], at__gte=now - 2 * FINISHED_FOR
            )
            .values_list("metric", "at")
            .distinct()
        )
    if names[True]:
        stored.update(
            (metric, _midnight(day))
            for metric, day in DailySample.objects.filter(metric__in=names[True])
            .values_list("metric", "day")
            .distinct()
        )
    return stored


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
    # Not at the top: that module takes the limit of the daily rows from here.
    from apps.operations.releases import delete_old_markers

    now = timezone.now() if now is None else now
    today = now.astimezone(UTC).date()
    for day in _days_to_roll_up(today):
        roll_up_day(day)
    Sample.objects.filter(
        at__lt=_midnight(today - timedelta(days=SAMPLE_DAYS))
    ).delete()
    DailySample.objects.filter(
        day__lt=today - timedelta(days=DAILY_SAMPLE_DAYS)
    ).delete()
    delete_old_markers(now)


def _sampled_names() -> list[str]:
    """The metrics whose daily rows only the roll-up writes."""
    return [m.name for m in registry.metrics() if not m.cadence.daily]


def _last_rolled_up_day(today: date) -> date | None:
    # Daily and weekly metrics store their own daily rows during the day,
    # so those rows do not say that a day was rolled up.
    last: date | None = DailySample.objects.filter(
        metric__in=_sampled_names(), day__lt=today
    ).aggregate(day=Max("day"))["day"]
    return last


def _days_to_roll_up(today: date) -> list[date]:
    oldest: datetime | None = Sample.objects.aggregate(at=Min("at"))["at"]
    if oldest is None:
        return []
    start = oldest.astimezone(UTC).date()
    last = _last_rolled_up_day(today)
    if last is not None:
        start = max(start, last)
    return [start + timedelta(days=n) for n in range((today - start).days)]


# One row for each series and UTC day, from its samples. The roll-up stores
# it, and a year reads it for a day that has no stored row yet.
_DAYS_FROM_SAMPLES: Final = """
    SELECT metric, label, (at AT TIME ZONE 'UTC')::date AS day,
           min(value) AS minimum, avg(value) AS average, max(value) AS maximum,
           (array_agg(value ORDER BY at DESC))[1] AS last,
           CASE WHEN metric = ANY(%(totals)s) THEN sum(value) END AS total,
           count(*) AS samples
    FROM operations_sample
    WHERE at >= %(sampled_from)s AND at < %(sampled_until)s
"""
_ROLL_UP: Final = (
    """
    INSERT INTO operations_dailysample
        (metric, label, day, minimum, average, maximum, last, total, samples)
"""
    + _DAYS_FROM_SAMPLES
    + """
    GROUP BY metric, label, day
    ON CONFLICT (metric, label, day) DO UPDATE SET
        minimum = EXCLUDED.minimum,
        average = EXCLUDED.average,
        maximum = EXCLUDED.maximum,
        last = EXCLUDED.last,
        total = EXCLUDED.total,
        samples = EXCLUDED.samples
"""
)


def _total_names() -> list[str]:
    return [m.name for m in registry.metrics() if m.combine is Combine.TOTAL]


def roll_up_day(day: date) -> None:
    """Write one day's daily rows from its samples, in one statement.

    It takes every stored series, also one that has since left the
    registry, since the daily delete takes its samples too.
    """
    with connection.cursor() as cursor:
        cursor.execute(
            _ROLL_UP,
            {
                "totals": _total_names(),
                "sampled_from": _midnight(day),
                "sampled_until": _midnight(day + timedelta(days=1)),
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

_SAMPLE_SLOTS: Final = """
    SELECT metric, label, date_bin(%(step)s, at, %(epoch)s) AS slot,
           sum(value), avg(value), (array_agg(value ORDER BY at DESC))[1],
           max(value), count(*)
    FROM operations_sample
    WHERE metric = ANY(%(metrics)s) AND label = ANY(%(labels)s)
      AND at >= %(start)s AND at < %(end)s
    GROUP BY metric, label, slot
"""
# One statement, so it sees one moment: a roll-up or its delete that commits
# meanwhile is seen whole or not at all. A stored daily row always wins.
_DAILY_SLOTS: Final = (
    "WITH unrolled AS ("  # noqa: S608 - fixed text, every value is a bound parameter
    + _DAYS_FROM_SAMPLES
    + """
          AND metric = ANY(%(sampled)s) AND label = ANY(%(labels)s)
        GROUP BY metric, label, day
    ), days AS (
        SELECT metric, label, day, average, maximum, last, total, samples
        FROM operations_dailysample
        WHERE metric = ANY(%(metrics)s) AND label = ANY(%(labels)s)
          AND day >= %(start)s AND day < %(end)s
        UNION ALL
        SELECT metric, label, day, average, maximum, last, total, samples
        FROM unrolled
        WHERE NOT EXISTS (
            SELECT 1 FROM operations_dailysample AS stored
            WHERE stored.metric = unrolled.metric
              AND stored.label = unrolled.label
              AND stored.day = unrolled.day
        )
    )
    SELECT metric, label,
           date_bin(%(step)s, day::timestamp AT TIME ZONE 'UTC', %(epoch)s) AS slot,
           sum(total), sum(average * samples) / sum(samples),
           (array_agg(last ORDER BY day DESC))[1], max(maximum), sum(samples)
    FROM days
    GROUP BY metric, label, slot
"""
)


def read_series(
    names: Iterable[str], time_range: TimeRange, *, end: datetime | None = None
) -> dict[str, tuple[Series, ...]]:
    """Each metric's series over ``time_range``, one for each label.

    A label with nothing stored is there too, with only gaps. ``end`` in
    the past reads an earlier period. The step still being filled is left
    out while it has nothing stored, since that is not yet a gap.

    A year reads daily rows. A finished day of a sampled metric that has no
    row yet, because the roll-up is still to come or was missed, is worked
    out from its samples as the roll-up would. With no samples it is a gap.
    Today has no row until the roll-up, so such a year ends yesterday. A
    finished metric of a daily cadence ends with the last day that is counted.
    """
    now = timezone.now()
    end = now if end is None else min(end, now)
    metrics = [registry.get_metric(name) for name in dict.fromkeys(names)]
    by_window: dict[tuple[timedelta, datetime], list[Metric]] = {}
    for metric in metrics:
        step = max(time_range.step, metric.cadence.value)
        last = min(registry.floor(end, step), _newest_step(metric, step, now))
        by_window.setdefault((step, last), []).append(metric)
    found: dict[str, tuple[Series, ...]] = {}
    for (step, last), group in by_window.items():
        count = max(1, time_range.length // step)
        times = [last - n * step for n in reversed(range(count))]
        if _counts_whole_days(group[0]):
            # Between the roll-up and the count of a new day, the oldest one is
            # gone already. That is no gap.
            times = [at for at in times if at >= _first_kept_day(now)]
        slots = _read_slots(group, step, times[0], last + step, now)
        for metric in group:
            found[metric.name] = tuple(
                _series(metric, label, step, times, slots, now)
                for label in metric.labels
            )
    return {metric.name: found[metric.name] for metric in metrics}


def _counts_whole_days(metric: Metric) -> bool:
    return metric.finished and metric.cadence.daily


def _newest_step(metric: Metric, step: timedelta, now: datetime) -> datetime:
    """The newest step to show. It goes on still, except for a metric that
    counts whole days: its newest day has settled, and is stored by now."""
    if _counts_whole_days(metric):
        return last_settled_day(now - STORED_WITHIN)
    return registry.floor(now, step)


def last_shown_day(now: datetime) -> date:
    """The newest day that the reads give of a metric that counts whole days."""
    return last_settled_day(now - STORED_WITHIN).date()


def shown_days(count: int, now: datetime) -> list[date]:
    """The newest ``count`` days that the reads may give of such a metric, oldest
    first. A day whose rows the roll-up has deleted is not one of them."""
    last = _midnight(last_shown_day(now))
    days = (last - n * _ONE_DAY for n in reversed(range(count)))
    return [day.date() for day in days if day >= _first_kept_day(now)]


def _read_slots(
    metrics: list[Metric],
    step: timedelta,
    start: datetime,
    end: datetime,
    now: datetime,
) -> _Slots:
    """The stored steps of ``metrics`` from ``start`` until ``end``."""
    if step < _ONE_DAY:
        return _sample_slots(metrics, step, start, end)
    sampled = [metric.name for metric in metrics if not metric.cadence.daily]
    today = registry.floor(now, _ONE_DAY)
    # Only days since the last roll-up can lack their rows. A roll-up that
    # commits after this question only makes some of them stored.
    last = _last_rolled_up_day(today.date()) if sampled else None
    return _slots(
        _DAILY_SLOTS,
        metrics,
        step,
        start=start.date(),
        end=end.date(),
        sampled=sampled,
        totals=_total_names(),
        sampled_from=start if last is None else max(start, _midnight(last)),
        sampled_until=min(end, today),
    )


def _sample_slots(
    metrics: list[Metric], step: timedelta, start: datetime, end: datetime
) -> _Slots:
    return _slots(_SAMPLE_SLOTS, metrics, step, start=start, end=end)


def _slots(sql: str, metrics: list[Metric], step: timedelta, **params: Any) -> _Slots:
    params |= {
        "step": step,
        "epoch": registry.EPOCH,
        "metrics": [metric.name for metric in metrics],
        "labels": sorted({label for metric in metrics for label in metric.labels}),
    }
    with connection.cursor() as cursor:
        cursor.execute(sql, params)
        return {
            (metric, label, at): _Slot(total, average, last, highest, samples)
            for metric, label, at, total, average, last, highest, samples in cursor
        }


def _samples_due(metric: Metric, at: datetime, step: timedelta, now: datetime) -> float:
    """How many samples the step from ``at`` should hold by ``now``.

    A step still being filled holds only those whose time has passed. The
    sample of ``now`` itself may not be taken yet, so it does not count.
    """
    newest = _slot(metric.cadence, now)
    if metric.finished:
        # The step that ended last may not be stored yet.
        newest -= metric.cadence.value
    until = max(at, min(at + step, newest))
    return (until - at) / metric.cadence.value


def _may_come(metric: Metric, at: datetime, step: timedelta, now: datetime) -> bool:
    """Whether a step at the end with nothing stored is not a gap yet."""
    end = at + step
    return now < end or (metric.finished and now < end + STORED_WITHIN)


def _series(
    metric: Metric,
    label: str,
    step: timedelta,
    times: list[datetime],
    slots: _Slots,
    now: datetime,
) -> Series:
    # Only the end is left open. A step before a newer number is a gap, also
    # when it ended just now.
    until = len(times)
    while until and (metric.name, label, times[until - 1]) not in slots:
        if not _may_come(metric, times[until - 1], step, now):
            break
        until -= 1
    points = []
    for at in times[:until]:
        slot = slots.get((metric.name, label, at))
        if slot is None:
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


def read_totals(
    names: Iterable[str], time_range: TimeRange, *, periods_back: int = 0
) -> dict[tuple[str, str], float]:
    """What each series adds up to over ``time_range``, by metric and label.

    From the stored rows only. A series with none is left out, so the
    result is small for a ranking. The metrics share one cadence, and are all
    finished or none is. ``periods_back`` reads the same length earlier. Mind
    how long the rows are kept: 30 days, or 397 for a daily metric.
    """
    metrics = [registry.get_metric(name) for name in dict.fromkeys(names)]
    now = timezone.now()
    step = max(time_range.step, metrics[0].cadence.value)
    end = _newest_step(metrics[0], step, now) + step
    end -= periods_back * time_range.length
    start = end - time_range.length
    if _counts_whole_days(metrics[0]):
        # As ``shown_days``: the next roll-up deletes the day before it.
        start = max(start, _first_kept_day(now))
    totals: dict[tuple[str, str], float] = {}
    for (name, label, _), slot in _read_slots(metrics, step, start, end, now).items():
        totals[name, label] = totals.get((name, label), 0) + (slot.total or 0)
    return totals


def read_days(
    name: str, days: int, *, labels: Iterable[str] | None = None
) -> dict[tuple[str, date], float]:
    """What each label of a metric, or each of ``labels``, adds up to on each of
    the newest ``days`` UTC days. The last one is today, or the last day that is
    counted for a metric that counts whole days. A day without a row is left
    out."""
    metric = registry.get_metric(name)
    if labels is not None:
        for label in (labels := tuple(labels)):
            registry.check_series(name, label)
        metric = replace(metric, labels=labels)
    now = timezone.now()
    end = _newest_step(metric, _ONE_DAY, now) + _ONE_DAY
    start = end - days * _ONE_DAY
    if metric.cadence.daily:
        rows = _read_slots([metric], _ONE_DAY, start, end, now)
    else:
        # From the samples, which hold today too. The step is a day, and the
        # times are those of UTC.
        rows = _sample_slots([metric], _ONE_DAY, start, end)
    return {
        (label, at.date()): slot.total or 0 for (_, label, at), slot in rows.items()
    }


def read_times(name: str, since: datetime) -> set[datetime]:
    """The times from ``since`` on at which the metric has a sample."""
    metric = registry.get_metric(name)
    return set(
        Sample.objects.filter(metric=metric.name, at__gte=since)
        .values_list("at", flat=True)
        .distinct()
    )


def windows_without_hour(name: str, now: datetime) -> list[datetime]:
    """The 5 minutes that the counters still hold and whose hour has no
    sample of this hourly metric yet. A page adds them to the stored totals.

    An older hour is stored already or stays a gap, here as in the charts.
    """
    hour, window = Cadence.HOUR.value, Cadence.FIVE_MINUTES.value
    first = first_known_step(now, hour)
    stored = read_times(name, first)
    starts = [first + n * window for n in range((now - first) // window + 1)]
    return [at for at in starts if registry.floor(at, hour) not in stored]


def last_sample_at() -> datetime | None:
    """The time of the newest sample, to warn about old data (OD25).

    It is the start of the sample's 5 minutes, not when it was taken. So it
    is 3 to 8 minutes old when all is well.
    """
    latest: datetime | None = Sample.objects.aggregate(at=Max("at"))["at"]
    return latest


def read_latest(
    names: Iterable[str], since: datetime
) -> dict[tuple[str, str], tuple[datetime, float]]:
    """The newest sample of each series of ``names`` from ``since`` on, as
    its time and value, by metric and label. A series without one is left
    out. One query."""
    metrics = [registry.get_metric(name).name for name in dict.fromkeys(names)]
    rows = (
        Sample.objects.filter(metric__in=metrics, at__gte=since)
        .order_by("metric", "label", "-at")
        .distinct("metric", "label")
        .values_list("metric", "label", "at", "value")
    )
    return {(metric, label): (at, value) for metric, label, at, value in rows}


def read_latest_days(
    names: Iterable[str], since: date
) -> dict[tuple[str, str], tuple[date, float]]:
    """The same as ``read_latest`` for daily metrics: the newest daily row of
    each series from ``since`` on, as its day and last value. One query."""
    metrics = [registry.get_metric(name).name for name in dict.fromkeys(names)]
    rows = (
        DailySample.objects.filter(metric__in=metrics, day__gte=since)
        .order_by("metric", "label", "-day")
        .distinct("metric", "label")
        .values_list("metric", "label", "day", "last")
    )
    return {(metric, label): (day, value) for metric, label, day, value in rows}


def read_samples(
    names: Iterable[str], since: datetime
) -> dict[tuple[str, datetime], float]:
    """The samples from ``since`` on of metrics without labels, by metric and
    time. It returns every row, so ask for the last hours only, or for a metric
    of the hour."""
    metrics = [registry.get_metric(name).name for name in dict.fromkeys(names)]
    rows = Sample.objects.filter(metric__in=metrics, label="", at__gte=since)
    return {
        (metric, at): value
        for metric, at, value in rows.values_list("metric", "at", "value")
    }


# percentile_disc returns one of the stored values, so a count stays a whole
# number, and one hour far out of range moves neither end.
_USUAL: Final = """
    SELECT metric, extract(hour FROM at AT TIME ZONE 'UTC')::int AS hour,
           percentile_disc(0.1) WITHIN GROUP (ORDER BY value),
           percentile_disc(0.9) WITHIN GROUP (ORDER BY value)
    FROM operations_sample
    WHERE metric = ANY(%(metrics)s) AND label = ''
      AND at >= %(start)s AND at < %(end)s
    GROUP BY metric, hour
    HAVING count(*) >= %(least)s
"""

# The low and the high end of the usual range, by metric and UTC hour of day.
type Usual = dict[tuple[str, int], tuple[float, float]]


def read_usual(names: Iterable[str], now: datetime) -> Usual:
    """What each hour of the day usually holds, for hourly metrics without
    labels: 8 of 10 days are inside. One query.

    From the 4 weeks before the hours that the Security tab judges
    (``SECURITY_SPIKE_HOURS``), so a spike never raises its own limit. An hour
    of the day with too few samples is left out: nothing is usual there yet.
    """
    hour = Cadence.HOUR.value
    end = registry.floor(now, hour) - SECURITY_SPIKE_HOURS * hour
    with connection.cursor() as cursor:
        cursor.execute(
            _USUAL,
            {
                "metrics": [registry.get_metric(name).name for name in names],
                "start": end - USUAL_DAYS * _ONE_DAY,
                "end": end,
                "least": USUAL_LEAST_DAYS,
            },
        )
        return {(metric, hour): (low, high) for metric, hour, low, high in cursor}
