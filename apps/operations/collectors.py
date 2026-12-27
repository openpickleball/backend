"""The functions that read each metric (#804, ADR 0165).

``OperationsConfig.ready()`` imports this module, which registers them.
Beat and the web processes load it too, so import models and
``config.operations`` inside a function, never at the top.

A collector takes the time of the run and returns its readings. It leaves
out what it cannot know, which shows as a gap, and returns 0 for a real
zero (OD21). When it raises, nothing of it is stored (OD17).
"""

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
