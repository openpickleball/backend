"""The functions that read each metric (#804, ADR 0165).

``OperationsConfig.ready()`` imports this module, which registers them.
Beat and the web processes load it too, so import models and
``config.operations`` inside a function, never at the top.

A collector takes the time of the run and returns its readings. It leaves
out what it cannot know, which shows as a gap, and returns 0 for a real
zero (OD21). When it raises, nothing of it is stored (OD17). A collector of
finished metrics takes the start of a step that has ended (OD22).
"""

from collections import Counter
from collections.abc import Iterable
from datetime import datetime
from typing import Final

from django.conf import settings

from apps.operations.registry import (
    ALL_STAFF,
    Cadence,
    Combine,
    Metric,
    Reading,
    Unit,
    collector,
)
from config import task_counters
from config.counters import WINDOW_SECONDS

QUEUE_LENGTH: Final = Metric(
    name="queue_length",
    title="Tasks waiting",
    unit=Unit.COUNT,
    cadence=Cadence.FIVE_MINUTES,
    combine=Combine.HIGHEST,
    seen_by=ALL_STAFF,
    typical=3,
    labels=tuple(str(queue.name) for queue in settings.CELERY_TASK_QUEUES),
)
EMAILS_WAITING: Final = Metric(
    name="emails_waiting",
    title="Emails waiting",
    unit=Unit.COUNT,
    cadence=Cadence.FIVE_MINUTES,
    combine=Combine.HIGHEST,
    seen_by=ALL_STAFF,
    typical=2,
)
OLDEST_EMAIL_AGE: Final = Metric(
    name="oldest_email_age",
    title="Age of the oldest waiting email",
    unit=Unit.SECONDS,
    cadence=Cadence.FIVE_MINUTES,
    combine=Combine.HIGHEST,
    seen_by=ALL_STAFF,
    typical=20,
)
WORKER_HEARTBEAT_AGE: Final = Metric(
    name="worker_heartbeat_age",
    title="Time since the worker's heartbeat",
    unit=Unit.SECONDS,
    cadence=Cadence.FIVE_MINUTES,
    combine=Combine.HIGHEST,
    seen_by=ALL_STAFF,
    typical=180,
)
# What the worker counts (config/task_counters.py), stored after it ended.
WORKER_BUSY: Final = Metric(
    name="worker_busy",
    title="How busy the worker is",
    unit=Unit.PERCENT,
    cadence=Cadence.FIVE_MINUTES,
    combine=Combine.AVERAGE,
    seen_by=ALL_STAFF,
    typical=8,
    finished=True,
)
# The ways a run can end, as the counters name them.
ENDS: Final = ("succeeded", "failed", "retried", "unfinished")
TASKS_ENDED: Final = Metric(
    name="tasks_ended",
    title="Task runs by how they ended",
    unit=Unit.COUNT,
    cadence=Cadence.HOUR,
    combine=Combine.TOTAL,
    seen_by=ALL_STAFF,
    typical=40,
    labels=ENDS,
    finished=True,
)


def _each_task(name: str, title: str, typical: float, unit: Unit) -> Metric:
    """A number for each task, stored only where it is not zero."""
    return Metric(
        name=name,
        title=title,
        unit=unit,
        cadence=Cadence.HOUR,
        combine=Combine.TOTAL,
        seen_by=ALL_STAFF,
        typical=typical,
        labels=task_counters.LABELS,
        ranking=True,
        finished=True,
    )


TASK_STARTS: Final = _each_task("task_starts", "Runs started", 4, Unit.COUNT)
TASK_SUCCESSES: Final = _each_task("task_successes", "Runs succeeded", 4, Unit.COUNT)
TASK_FAILURES: Final = _each_task("task_failures", "Runs failed", 0.1, Unit.COUNT)
TASK_RETRIES: Final = _each_task("task_retries", "Runs retried", 0.1, Unit.COUNT)
TASK_UNFINISHED: Final = _each_task(
    "task_unfinished", "Runs that never finished", 0.07, Unit.COUNT
)
TASK_SECONDS: Final = _each_task("task_seconds", "Run time", 2, Unit.SECONDS)
# Each metric with the name of its counter.
TASK_COUNTS: Final = (
    (TASK_STARTS, "started"),
    (TASK_SUCCESSES, "succeeded"),
    (TASK_FAILURES, "failed"),
    (TASK_RETRIES, "retried"),
    (TASK_UNFINISHED, "unfinished"),
)


def _age(at: datetime, now: datetime) -> float:
    return max(0.0, (now - at).total_seconds())


@collector(QUEUE_LENGTH, database=False)
def read_queue_lengths(now: datetime) -> Iterable[Reading]:
    # Beat sends send-due-webhook-events each minute, in the same second as
    # the sampler, so ``webhooks`` can read 1 with nothing stuck. A warning
    # must not start at 1.
    from config import operations

    return [
        Reading(QUEUE_LENGTH.name, size, name)
        for name, size in operations.broker_queue_sizes().items()
    ]


@collector(EMAILS_WAITING, OLDEST_EMAIL_AGE)
def read_email_outbox(now: datetime) -> Iterable[Reading]:
    from config import operations

    outbox = operations.email_outbox()
    age = 0.0 if outbox.oldest is None else _age(outbox.oldest, now)
    return [
        Reading(EMAILS_WAITING.name, outbox.waiting),
        Reading(OLDEST_EMAIL_AGE.name, age),
    ]


@collector(WORKER_HEARTBEAT_AGE, database=False)
def read_worker_heartbeat(now: datetime) -> Iterable[Reading]:
    from config import operations

    heartbeat = operations.worker_heartbeat()
    if heartbeat is None:
        return []
    return [Reading(WORKER_HEARTBEAT_AGE.name, _age(heartbeat.at, now))]


@collector(WORKER_BUSY, database=False)
def read_worker_busy(start: datetime) -> Iterable[Reading]:
    [counts] = task_counters.read_counts([start.timestamp()])
    # Without a mark of the main process nothing is known (OD23).
    ticks = counts.get("ticks", 0)
    if not ticks:
        return []
    return [Reading(WORKER_BUSY.name, 100 * counts.get("busy", 0) / ticks)]


@collector(
    TASKS_ENDED,
    *(metric for metric, _ in TASK_COUNTS),
    TASK_SECONDS,
    database=False,
)
def read_task_runs(start: datetime) -> Iterable[Reading]:
    first = int(start.timestamp())
    length = int(Cadence.HOUR.value.total_seconds())
    windows = task_counters.read_counts(range(first, first + length, WINDOW_SECONDS))
    if not any(windows):
        return []
    # One lost window never hides the others (OD23).
    counts: Counter[str] = Counter()
    for window in windows:
        counts.update(window)
    return [
        *(
            Reading(
                TASKS_ENDED.name,
                sum(counts[f"{end}:{task}"] for task in task_counters.LABELS),
                end,
            )
            for end in ENDS
        ),
        *(
            Reading(metric.name, counts[f"{counter}:{task}"], task)
            for metric, counter in TASK_COUNTS
            for task in task_counters.LABELS
        ),
        *(
            Reading(TASK_SECONDS.name, counts[f"ms:{task}"] / 1000, task)
            for task in task_counters.LABELS
        ),
    ]
