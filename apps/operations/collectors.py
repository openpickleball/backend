"""The functions that read each metric (#804, ADR 0165).

``OperationsConfig.ready()`` imports this module, which registers them.
Beat and the web processes load it too, so import models and
``config.operations`` inside a function, never at the top.

A collector takes the time of the run and returns its readings. It leaves
out what it cannot know, which shows as a gap, and returns 0 for a real
zero (OD21). When it raises, nothing of it is stored (OD17). A collector of
finished metrics takes the start of a step that has ended (OD22).
"""

import logging
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime
from typing import Final

from celery.exceptions import SoftTimeLimitExceeded
from django.conf import settings
from django.core.cache import cache

from apps.operations.registry import (
    ALL_STAFF,
    SUPERUSERS,
    Cadence,
    Combine,
    Metric,
    Reading,
    Unit,
    collector,
    floor,
)
from apps.operations.thresholds import valkey_limit
from config import response_times, security_counts, service_calls, task_counters
from config.counters import WINDOW_SECONDS
from config.security_counts import REASONS, Kind
from config.service_calls import Result, Service

logger = logging.getLogger(__name__)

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


# The calls to outside services (config/service_calls.py). None for the
# breached password check: its calls are mostly sign-ups (OD32).
CHARTED_SERVICES: Final = (
    (Service.EMAIL, "Email"),
    (Service.PICTURES, "Pictures"),
    (Service.PUSH, "Push notifications"),
    (Service.STATUS_CHECKS, "Status checks"),
)


def _service_metric(name: str, title: str, labels: Iterable[str]) -> Metric:
    return Metric(
        name=name,
        title=title,
        unit=Unit.COUNT,
        cadence=Cadence.HOUR,
        combine=Combine.TOTAL,
        seen_by=ALL_STAFF,
        typical=3,
        labels=tuple(labels),
        finished=True,
    )


SERVICE_CALLS: Final = {
    service: _service_metric(
        f"{service}_calls",
        f"{title}: calls by result",
        [result.value for result in Result],
    )
    for service, title in CHARTED_SERVICES
}
# Counts in fixed ranges, because percentiles cannot be combined (OD30).
SERVICE_CALL_TIMES: Final = {
    service: _service_metric(
        f"{service}_call_times",
        f"{title}: calls by response time",
        response_times.LABELS,
    )
    for service, title in CHARTED_SERVICES
}

# What OPEN refused (#816). A total can be zero, and a reason is stored only
# when it was counted, so the many reasons cost rows only while they happen.
SECURITY_TITLES: Final = {
    Kind.FAILED_SIGN_INS: "Failed sign-ins",
    Kind.FAILED_SECOND_FACTORS: "Failed two-factor codes",
    Kind.RATE_LIMITED: "Requests over a limit",
    Kind.PARTNER_TOKENS: "Refused partner tokens",
    Kind.OUTBOUND: "Refused outbound requests",
    Kind.ADMIN_VISITS: "Refused admin visits",
}


def _security_metric(name: str, title: str, labels: Iterable[str] = ()) -> Metric:
    return Metric(
        name=name,
        title=title,
        unit=Unit.COUNT,
        cadence=Cadence.HOUR,
        combine=Combine.TOTAL,
        seen_by=SUPERUSERS,
        typical=3,
        labels=tuple(labels) or ("",),
        ranking=bool(labels),
        finished=True,
    )


SECURITY_TOTALS: Final = {
    kind: _security_metric(f"security_{kind}", title)
    for kind, title in SECURITY_TITLES.items()
}
SECURITY_REASONS: Final = {
    kind: _security_metric(
        f"security_{kind}_by_reason", f"{title} by reason", REASONS[kind]
    )
    for kind, title in SECURITY_TITLES.items()
    if REASONS[kind]
}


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


def _windows(start: datetime) -> Sequence[int]:
    """The start of each 5 minutes of the hour from ``start``."""
    first = int(start.timestamp())
    length = int(Cadence.HOUR.value.total_seconds())
    return range(first, first + length, WINDOW_SECONDS)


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
    windows = task_counters.read_counts(_windows(start))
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


@collector(
    *(
        metric
        for service, _ in CHARTED_SERVICES
        for metric in (SERVICE_CALLS[service], SERVICE_CALL_TIMES[service])
    ),
    database=False,
)
def read_service_calls(start: datetime) -> Iterable[Reading]:
    windows, counting = service_calls.read_counts(_windows(start))
    # Without a call there is no key. The worker's own marks then tell that
    # counting worked, so the hour is zero and not a gap (OD23).
    if not counting:
        return []
    counts: Counter[str] = Counter()
    for window in windows:
        counts.update(window)
    return [
        Reading(metric.name, counts[f"{service}:{label}"], label)
        for metrics in (SERVICE_CALLS, SERVICE_CALL_TIMES)
        for service, metric in metrics.items()
        for label in metric.labels
    ]


# The data stores (#809)


def _five_minutes(
    name: str,
    title: str,
    unit: Unit,
    combine: Combine,
    typical: float,
    labels: tuple[str, ...] = ("",),
) -> Metric:
    return Metric(
        name=name,
        title=title,
        unit=unit,
        cadence=Cadence.FIVE_MINUTES,
        combine=combine,
        seen_by=ALL_STAFF,
        typical=typical,
        labels=labels,
    )


POSTGRES_SIZE: Final = Metric(
    name="postgres_size",
    title="Size of the database",
    unit=Unit.BYTES,
    cadence=Cadence.HOUR,
    combine=Combine.LAST,
    seen_by=ALL_STAFF,
    typical=2e9,
)
POSTGRES_CONNECTIONS: Final = _five_minutes(
    "postgres_connections",
    "Connections to Postgres",
    Unit.COUNT,
    Combine.HIGHEST,
    8,
    # ``other`` also holds those that OPEN may not look into.
    ("total", "active", "idle", "idle_in_transaction", "other", "limit"),
)
POSTGRES_OLDEST_TRANSACTION: Final = _five_minutes(
    "postgres_oldest_transaction",
    "Longest open transaction",
    Unit.SECONDS,
    Combine.HIGHEST,
    1,
)
POSTGRES_ROUND_TRIP: Final = _five_minutes(
    "postgres_round_trip",
    "Round trip to Postgres",
    Unit.SECONDS,
    Combine.HIGHEST,
    0.001,
)
POSTGRES_TRANSACTIONS: Final = _five_minutes(
    "postgres_transactions",
    "Transactions",
    Unit.COUNT,
    Combine.TOTAL,
    900,
    ("committed", "rolled_back"),
)
POSTGRES_DEADLOCKS: Final = _five_minutes(
    "postgres_deadlocks", "Deadlocks", Unit.COUNT, Combine.TOTAL, 0.05
)
POSTGRES_HIT_RATE: Final = _five_minutes(
    "postgres_hit_rate",
    "Reads that Postgres had in memory",
    Unit.PERCENT,
    Combine.AVERAGE,
    97,
)
VALKEY_MEMORY: Final = _five_minutes(
    "valkey_memory",
    "Memory of Valkey",
    Unit.BYTES,
    Combine.HIGHEST,
    5e7,
    ("used", "limit"),
)
VALKEY_COMMANDS: Final = _five_minutes(
    "valkey_commands",
    "Commands to Valkey a second",
    Unit.COUNT,
    Combine.AVERAGE,
    20,
)
VALKEY_HIT_RATE: Final = _five_minutes(
    "valkey_hit_rate",
    "Reads that Valkey had the key for",
    Unit.PERCENT,
    Combine.AVERAGE,
    80,
)
VALKEY_KEYS_REMOVED: Final = _five_minutes(
    "valkey_keys_removed",
    "Keys that Valkey removed",
    Unit.COUNT,
    Combine.TOTAL,
    30,
    ("evicted", "expired"),
)
VALKEY_ROUND_TRIP: Final = _five_minutes(
    "valkey_round_trip",
    "Round trip to Valkey",
    Unit.SECONDS,
    Combine.HIGHEST,
    0.001,
)

# How long the counters of one run wait for the next.
_KEPT_SECONDS: Final = 900
# How much less than the time between two runs Valkey's uptime may grow. Each
# run asks Valkey some seconds after it began, and not always as many.
_UPTIME_SLACK_SECONDS: Final = 30


def _counted_since(
    store: str,
    now: datetime,
    numbers: dict[str, int],
    reset_at: datetime | None = None,
) -> tuple[dict[str, int], float] | None:
    """How much each counter grew since the run before, and in how many
    seconds. It keeps ``numbers`` in the cache for the next run.

    None when that is not known, which stores a gap (OD21): there is no
    reading of exactly the 5 minutes before, a counter went down, or the
    counters were reset. A sum over a missed run would look like a peak.
    """
    key = f"operations:previous:{store}"
    try:
        before: object = cache.get(key)
        cache.set(key, (now, reset_at, numbers), _KEPT_SECONDS)
    except SoftTimeLimitExceeded:
        raise
    except Exception as exc:  # What else was read is still stored.
        logger.warning("The last %s counters failed: %s", store, type(exc).__name__)
        return None
    match before:
        # An older release may have kept another shape.
        case (datetime() as at, old_reset_at, dict() as old) if at.tzinfo:
            pass
        case _:
            return None
    step = Cadence.FIVE_MINUTES.value
    if floor(at, step) != floor(now, step) - step or old_reset_at != reset_at:
        return None
    grown = {
        name: number - old[name]
        for name, number in numbers.items()
        if isinstance(old.get(name), int)
    }
    if len(grown) < len(numbers) or min(grown.values()) < 0:
        return None
    return grown, (now - at).total_seconds()


def _hit_rate(metric: Metric, hits: int, misses: int) -> list[Reading]:
    """No reading when nothing was read."""
    reads = hits + misses
    return [Reading(metric.name, 100 * hits / reads)] if reads else []


def _by_label(metric: Metric, values: Mapping[str, float]) -> list[Reading]:
    return [Reading(metric.name, value, label) for label, value in values.items()]


@collector(POSTGRES_CONNECTIONS, POSTGRES_OLDEST_TRANSACTION)
def read_postgres_sessions(now: datetime) -> Iterable[Reading]:
    from config import data_stores

    found = data_stores.postgres_sessions()
    return [
        *_by_label(
            POSTGRES_CONNECTIONS,
            {
                "total": found.total,
                "active": found.active,
                "idle": found.idle,
                "idle_in_transaction": found.idle_in_transaction,
                "other": found.other + found.hidden,
                "limit": found.limit,
            },
        ),
        Reading(POSTGRES_OLDEST_TRANSACTION.name, found.oldest_transaction),
    ]


@collector(POSTGRES_SIZE)
def read_postgres_size(now: datetime) -> Iterable[Reading]:
    from config import data_stores

    return [Reading(POSTGRES_SIZE.name, data_stores.database_size())]


@collector(POSTGRES_ROUND_TRIP)
def read_postgres_round_trip(now: datetime) -> Iterable[Reading]:
    from config import data_stores

    return [Reading(POSTGRES_ROUND_TRIP.name, data_stores.postgres_round_trip())]


# Its transaction ends before it waits for the cache.
@collector(POSTGRES_TRANSACTIONS, POSTGRES_DEADLOCKS, POSTGRES_HIT_RATE, database=False)
def read_postgres_rates(now: datetime) -> Iterable[Reading]:
    from config import data_stores, operations

    found = operations.db_check(data_stores.postgres_counters)()
    numbers = {
        "committed": found.committed,
        "rolled_back": found.rolled_back,
        "deadlocks": found.deadlocks,
        "hits": found.hits,
        "reads": found.reads,
    }
    counted = _counted_since("postgres", now, numbers, found.reset_at)
    if counted is None:
        return []
    grown, _ = counted
    ends = {name: grown[name] for name in POSTGRES_TRANSACTIONS.labels}
    return [
        *_by_label(POSTGRES_TRANSACTIONS, ends),
        Reading(POSTGRES_DEADLOCKS.name, grown["deadlocks"]),
        *_hit_rate(POSTGRES_HIT_RATE, grown["hits"], grown["reads"]),
    ]


@collector(
    VALKEY_MEMORY,
    VALKEY_COMMANDS,
    VALKEY_HIT_RATE,
    VALKEY_KEYS_REMOVED,
    database=False,
)
def read_valkey(now: datetime) -> Iterable[Reading]:
    from config import data_stores

    found = data_stores.valkey_info()
    memory = {"used": found.used_memory}
    if limit := valkey_limit(found.maxmemory):
        memory["limit"] = limit
    readings = _by_label(VALKEY_MEMORY, memory)
    numbers = {
        "commands": found.total_commands_processed,
        "hits": found.keyspace_hits,
        "misses": found.keyspace_misses,
        "evicted": found.evicted_keys,
        "expired": found.expired_keys,
        "uptime": found.uptime_in_seconds,
    }
    counted = _counted_since("valkey", now, numbers)
    if counted is None:
        return readings
    grown, seconds = counted
    # Valkey started again meanwhile. Soon after an earlier start, no number
    # needs to be lower than before.
    if grown["uptime"] < seconds - _UPTIME_SLACK_SECONDS:
        return readings
    removed = {name: grown[name] for name in VALKEY_KEYS_REMOVED.labels}
    return [
        *readings,
        Reading(VALKEY_COMMANDS.name, grown["commands"] / seconds),
        *_hit_rate(VALKEY_HIT_RATE, grown["hits"], grown["misses"]),
        *_by_label(VALKEY_KEYS_REMOVED, removed),
    ]


@collector(VALKEY_ROUND_TRIP, database=False)
def read_valkey_round_trip(now: datetime) -> Iterable[Reading]:
    from config import data_stores

    return [Reading(VALKEY_ROUND_TRIP.name, data_stores.valkey_round_trip())]


@collector(*SECURITY_TOTALS.values(), *SECURITY_REASONS.values(), database=False)
def read_security_counts(start: datetime) -> Iterable[Reading]:
    counts = security_counts.read_hour(start.timestamp())
    # Without a mark of the readiness check nothing is known (OD23).
    if not counts.get(security_counts.TICKS):
        return []
    totals = Counter(counts)
    for kind, reasons in REASONS.items():
        for reason in reasons:
            totals[str(kind)] += counts.get(f"{kind}:{reason}", 0)
    return [
        *(Reading(m.name, totals[str(kind)]) for kind, m in SECURITY_TOTALS.items()),
        *(
            Reading(metric.name, counts.get(f"{kind}:{reason}", 0), reason)
            for kind, metric in SECURITY_REASONS.items()
            for reason in metric.labels
        ),
    ]
