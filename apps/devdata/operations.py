"""Made-up operations history for local development (#804, ADR 0165).

``seed_operations`` replaces the history with made-up numbers for every
registered metric and all four chart ranges, so a new metric needs no
change here. The numbers follow a wave around the metric's ``typical``
value, with gaps and spikes at fixed times before now. About 1 in 200
single samples is missing, as after a failed collector.
"""

import random
from datetime import UTC, datetime, timedelta
from typing import Any, Final

from django.db import connection, transaction

from apps.operations import registry
from apps.operations.models import DailySample, Sample
from apps.operations.registry import Combine, Metric, Unit
from apps.operations.services import (
    DAILY_SAMPLE_DAYS,
    SAMPLE_DAYS,
    roll_up,
)

# (how long ago it began, how long it lasted), for 24 hours, 7 days, 30
# days, and 13 months. For a metric sampled every 5 minutes or every hour,
# each covers a whole step of its range. A daily or weekly metric shows
# only the ones for 13 months: it has few points in a shorter range, and
# one in 24 hours.
type _Window = tuple[timedelta, timedelta]
GAPS: Final[tuple[_Window, ...]] = (
    (timedelta(hours=6), timedelta(minutes=90)),
    (timedelta(days=3), timedelta(hours=5)),
    (timedelta(days=100), timedelta(days=9)),
)
# The gap for 30 days, from 06:00 to 20:00 UTC, 16 days ago: over half of
# one day at any time of the run, so that day is marked incomplete.
DAYTIME_GAP: Final = (timedelta(days=16) - timedelta(hours=6), timedelta(hours=14))
SPIKES: Final[tuple[_Window, ...]] = (
    (timedelta(hours=3), timedelta(minutes=90)),
    (timedelta(days=2), timedelta(hours=2)),
    (timedelta(days=12), timedelta(hours=8)),
    (timedelta(days=60), timedelta(days=8)),
)
SPIKE_FACTOR: Final = 8
MISSING_SHARE: Final = 1 / 200

_DAY: Final = timedelta(days=1)

# One made-up value for each label and time. The lowest is 0.45 of the
# typical value, so none is negative.
_VALUES: Final = """
    WITH drawn AS (
        SELECT label, at,
               least(
                   %(typical)s::float8
                   * (1 + 0.4 * sin(2 * pi() * extract(epoch FROM at)::float8
                                    / %(wave)s)
                      + 0.3 * (random() - 0.5))
                   * CASE WHEN EXISTS (
                         SELECT 1 FROM unnest(%(spike_starts)s::timestamptz[],
                                              %(spike_ends)s::timestamptz[])
                             AS spike (starts, ends)
                         WHERE at >= starts AND at < ends
                     ) THEN %(spike_factor)s ELSE 1 END,
                   %(highest)s::float8
               ) AS value
        FROM unnest(%(labels)s::text[]) AS label,
             generate_series(%(start)s::timestamptz, %(stop)s::timestamptz,
                             %(step)s::interval) AS at
        WHERE at = %(always)s::timestamptz
           -- A spike may be a single hour, so none of it is left out.
           OR ((random() >= %(missing)s
                OR EXISTS (
                    SELECT 1 FROM unnest(%(spike_starts)s::timestamptz[],
                                         %(spike_ends)s::timestamptz[])
                        AS spike (starts, ends)
                    WHERE at >= starts AND at < ends
                ))
               AND NOT EXISTS (
                   SELECT 1 FROM unnest(%(gap_starts)s::timestamptz[],
                                        %(gap_ends)s::timestamptz[])
                       AS gap (starts, ends)
                   WHERE at >= starts AND at < ends
               ))
    ),
    made AS (
        SELECT label, at,
               -- Up as often as the part after the point says, so a count
               -- that is usually below 1 is 1 now and then, not always 0.
               CASE WHEN %(whole)s THEN floor(value + random()) ELSE value
               END AS value
        FROM drawn
    )
"""
_INSERT_SAMPLES: Final = (
    _VALUES  # noqa: S608 - fixed text, every value is a bound parameter
    + """
    INSERT INTO operations_sample (metric, label, at, value)
    SELECT %(metric)s, label, at, value FROM made
    WHERE value > 0 OR NOT %(ranking)s
    ON CONFLICT DO NOTHING
"""
)
_INSERT_DAILY: Final = (
    _VALUES  # noqa: S608 - fixed text, every value is a bound parameter
    + """
    INSERT INTO operations_dailysample
        (metric, label, day, minimum, average, maximum, last, total, samples)
    SELECT %(metric)s, label, (at AT TIME ZONE 'UTC')::date,
           CASE WHEN %(whole)s THEN floor(value * (1 - %(spread)s))
                ELSE value * (1 - %(spread)s) END,
           value,
           least(CASE WHEN %(whole)s THEN ceil(value * (1 + %(spread)s))
                      ELSE value * (1 + %(spread)s) END,
                 %(highest)s::float8),
           value,
           CASE WHEN %(adds_up)s THEN value * %(samples)s END,
           %(samples)s
    FROM made
    WHERE value > 0 OR NOT %(ranking)s
    ON CONFLICT DO NOTHING
"""
)


def seed_operations(now: datetime, rng: random.Random) -> int:
    """Replace the history with made-up numbers, and return how many metrics.

    It deletes every stored sample and daily row first, also real ones and
    those of metrics that have left the registry. A second run on top of a
    first would fill its gaps and could not cut new ones. A row that a
    local worker stores meanwhile stays.
    """
    now = now.astimezone(UTC)
    midnight = registry.floor(now, _DAY)
    first_sample = midnight - timedelta(days=SAMPLE_DAYS)
    first_day = midnight - timedelta(days=DAILY_SAMPLE_DAYS)
    metrics = registry.metrics()
    with transaction.atomic(), connection.cursor() as cursor:
        Sample.objects.all().delete()
        DailySample.objects.all().delete()
        # Postgres draws the numbers, repeatably within this transaction.
        cursor.execute("SELECT setseed(%s)", [rng.uniform(-1, 1)])
        for metric in metrics:
            step = metric.cadence.value
            stop = registry.floor(now, step)
            if metric.finished:
                # Its current step is stored only when it has ended.
                stop -= step
            if metric.cadence.daily:
                start = registry.floor(first_day, step)
                if start < first_day:
                    start += step
                cursor.execute(
                    _INSERT_DAILY,
                    # Its newest row is all a short range shows, so it is
                    # always there.
                    _params(metric, now, start, stop, step, always=stop),
                )
                continue
            cursor.execute(
                _INSERT_SAMPLES, _params(metric, now, first_sample, stop, step)
            )
            # The days before the kept samples, which the daily task would
            # have rolled up long ago.
            cursor.execute(
                _INSERT_DAILY,
                _params(metric, now, first_day, first_sample - _DAY, _DAY, spread=0.5),
            )
        roll_up(now)
    return len(metrics)


def _params(
    metric: Metric,
    now: datetime,
    start: datetime,
    stop: datetime,
    step: timedelta,
    *,
    spread: float = 0,
    always: datetime | None = None,
) -> dict[str, Any]:
    gaps = [(now - ago, now - ago + length) for ago, length in GAPS]
    ago, length = DAYTIME_GAP
    begins = registry.floor(now, _DAY) - ago
    gaps.append((begins, begins + length))
    spikes = [(now - ago, now - ago + length) for ago, length in SPIKES]
    return {
        "metric": metric.name,
        "labels": list(metric.labels),
        "typical": metric.typical,
        "ranking": metric.ranking,
        "whole": metric.unit in (Unit.COUNT, Unit.BYTES),
        "highest": 100.0 if metric.unit is Unit.PERCENT else float("inf"),
        "adds_up": metric.combine is Combine.TOTAL,
        "samples": step // metric.cadence.value,
        "spread": spread,
        "always": always,
        "start": start,
        "stop": stop,
        "step": step,
        # A wave of a day for samples, and of about a month for days.
        "wave": (_DAY if step < _DAY else 30 * _DAY).total_seconds(),
        # A rolled-up day is missing only in a long gap.
        "missing": MISSING_SHARE if step == metric.cadence.value else 0,
        "gap_starts": [start for start, _ in gaps],
        "gap_ends": [end for _, end in gaps],
        "spike_starts": [start for start, _ in spikes],
        "spike_ends": [end for _, end in spikes],
        "spike_factor": SPIKE_FACTOR,
    }
