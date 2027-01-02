"""The functions that read each metric (#804, ADR 0165).

``OperationsConfig.ready()`` imports this module, which registers them.
Beat and the web processes load it too, so import models and
``config.operations`` inside a function, never at the top. The one exception is
``audit_groups``, which needs ``AuditAction`` for its labels: every model is loaded
when ``ready()`` runs. So never import this module before that.

A collector takes the time of the run and returns its readings. It leaves
out what it cannot know, which shows as a gap, and returns 0 for a real
zero (OD21). When it raises, nothing of it is stored (OD17). A collector of
finished metrics takes the start of a step that has ended (OD22).
"""

import logging
import math
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime
from typing import Final

from celery.exceptions import SoftTimeLimitExceeded
from django.conf import settings
from django.core.cache import cache
from django.db.models import Case, Count, Min, Model, Q, Value, When

from apps.operations import delivery_records, match_records, review_queues
from apps.operations.audit_groups import GROUPS, AuditGroup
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
from apps.operations.review_queues import MODERATOR_QUESTIONS, QUEUES, ReviewQueue
from apps.operations.thresholds import valkey_limit
from config import (
    delivery_counts,
    request_counters,
    response_times,
    security_counts,
    service_calls,
    task_counters,
)
from config.counters import WINDOW_SECONDS
from config.delivery_counts import EmailEnd, EmailGroup, PushEnd
from config.request_counters import Area
from config.request_labels import (
    OPERATION_IDS,
    OTHER,
    PARTNER_CODES,
    PARTNER_FIELD_CODES,
)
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
    Kind.TOKEN_EXCHANGES: "Failed token exchanges",
    Kind.EXCHANGE_CALLERS: "Token exchanges without the server's secret",
    Kind.API_TOKENS: "Refused API tokens of AI assistants",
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


# The rating pipeline (#812)

RATING_DELAY: Final = _five_minutes(
    "rating_delay",
    "Age of the oldest change not in the ratings",
    Unit.SECONDS,
    Combine.HIGHEST,
    20,
)


def _ratings_metric(
    name: str,
    title: str,
    *,
    typical: float,
    cadence: Cadence = Cadence.HOUR,
    unit: Unit = Unit.COUNT,
    combine: Combine = Combine.HIGHEST,
    seen_by: str = ALL_STAFF,
    labels: tuple[str, ...] = ("",),
    finished: bool = False,
) -> Metric:
    return Metric(
        name=name,
        title=title,
        unit=unit,
        cadence=cadence,
        combine=combine,
        seen_by=seen_by,
        typical=typical,
        labels=labels,
        finished=finished,
    )


# From a match that counts to the live update that rated it, in fixed ranges
# (OD30). The worker measures it, because no stored row says when a match
# began to count (config/task_counters.py).
RATING_WAITS: Final = _ratings_metric(
    "rating_waits",
    "Live rating updates by how long the match waited",
    typical=3,
    combine=Combine.TOTAL,
    labels=task_counters.WAIT_LABELS,
    finished=True,
)
LIVE_UPDATES_REFUSED: Final = _ratings_metric(
    "live_updates_refused",
    "Matches the engine refused in a live update",
    typical=0.2,
    cadence=Cadence.DAY,
    combine=Combine.TOTAL,
    seen_by="matches.view_match",
    finished=True,
)
REPLAY_REQUESTS_WAITING: Final = _ratings_metric(
    "replay_requests_waiting", "Replay requests waiting", typical=1
)
UNRATED_MATCHES: Final = _ratings_metric(
    "unrated_matches", "Counted matches not rated yet", typical=2
)
OLDEST_UNRATED_AGE: Final = _ratings_metric(
    "oldest_unrated_age",
    "Age of the oldest unrated match",
    typical=600,
    unit=Unit.SECONDS,
)
ENGINE_SNAPSHOT_SIZE: Final = _ratings_metric(
    "engine_snapshot_size",
    "Size of the engine snapshot, rounded up to 100 KB",
    typical=3e6,
    unit=Unit.BYTES,
    combine=Combine.LAST,
)
# The two official ratings, and no other format (OD6). A test compares them
# with ``OFFICIAL_RATING_FORMATS``.
_OFFICIAL: Final = ("singles", "doubles")
PROVISIONAL_RATINGS: Final = _ratings_metric(
    "provisional_ratings",
    "Provisional ratings",
    typical=30,
    cadence=Cadence.DAY,
    combine=Combine.LAST,
    labels=_OFFICIAL,
)
SETTLED_RATINGS: Final = _ratings_metric(
    "settled_ratings",
    "Settled ratings",
    typical=300,
    cadence=Cadence.DAY,
    combine=Combine.LAST,
    seen_by="players.view_player",
    labels=_OFFICIAL,
)
COUNTED_MATCHES: Final = _ratings_metric(
    "counted_matches",
    "Counted matches",
    typical=2000,
    cadence=Cadence.DAY,
    combine=Combine.LAST,
    seen_by="matches.view_match",
)
# Weekly: the difference between two daily totals would show the day that
# somebody joined or left (OD8).
PLAYERS_TOTAL: Final = _ratings_metric(
    "players_total",
    "Players",
    typical=400,
    cadence=Cadence.WEEK,
    combine=Combine.LAST,
    seen_by="players.view_player",
)


@collector(RATING_DELAY)
def read_rating_delay(now: datetime) -> Iterable[Reading]:
    """The number behind the public rating status. It loads no snapshot."""
    from apps.ratings.freshness import rating_freshness

    age = rating_freshness().oldest_pending_age_seconds
    return [Reading(RATING_DELAY.name, age or 0)]


@collector(RATING_WAITS, database=False)
def read_rating_waits(start: datetime) -> Iterable[Reading]:
    windows = task_counters.read_counts(_windows(start))
    if not any(windows):
        return []
    return [
        Reading(
            RATING_WAITS.name,
            # One lost window never hides the others (OD23).
            sum(window.get(f"rating_wait:{label}", 0) for window in windows),
            label,
        )
        for label in RATING_WAITS.labels
    ]


@collector(LIVE_UPDATES_REFUSED)
def read_live_updates_refused(day: datetime) -> Iterable[Reading]:
    """Of one UTC day that is over."""
    from apps.ratings.models import LiveUpdateRefusal

    refused = LiveUpdateRefusal.objects.filter(
        created_at__gte=day, created_at__lt=day + Cadence.DAY.value
    )
    return [Reading(LIVE_UPDATES_REFUSED.name, refused.count())]


@collector(REPLAY_REQUESTS_WAITING)
def read_replay_requests(now: datetime) -> Iterable[Reading]:
    from apps.ratings.models import RatingReplayRequest

    return [Reading(REPLAY_REQUESTS_WAITING.name, RatingReplayRequest.objects.count())]


# One match between new players adds about a kilobyte, so the exact size would
# tell all staff how many players were rated for the first time (OD8, OD26).
_SNAPSHOT_SIZE_STEP: Final = 100_000
# A little over the hour that the key names.
_UNRATED_READ_KEPT_SECONDS: Final = 3700


# It opens its own transaction, after the cache has answered.
@collector(UNRATED_MATCHES, OLDEST_UNRATED_AGE, ENGINE_SNAPSHOT_SIZE, database=False)
def read_unrated_matches(now: datetime) -> Iterable[Reading]:
    """The one read that loads the engine snapshot, at most once an hour (OD19).

    The key is set before the load and names the hour. So a load that fails is
    not tried again until the next hour, and without the cache there is none.
    The number of matches is a gap while it would tell the total of counted
    matches (OD26).
    """
    from config import operations

    hour = floor(now, Cadence.HOUR.value)
    key = f"operations:unrated-read:{hour:%Y-%m-%d-%H}"
    if not cache.add(key, True, _UNRATED_READ_KEPT_SECONDS):
        return []
    found = operations.db_check(operations.unrated_matches)()
    age = 0.0 if found.oldest is None else _age(found.oldest, now)
    count = [] if found.count is None else [Reading(UNRATED_MATCHES.name, found.count)]
    return [
        *count,
        Reading(OLDEST_UNRATED_AGE.name, age),
        Reading(
            ENGINE_SNAPSHOT_SIZE.name,
            math.ceil(found.snapshot_bytes / _SNAPSHOT_SIZE_STEP) * _SNAPSHOT_SIZE_STEP,
        ),
    ]


@collector(PROVISIONAL_RATINGS, SETTLED_RATINGS)
def read_rating_totals(now: datetime) -> Iterable[Reading]:
    from config import operations

    counts = operations.official_rating_counts()
    return [
        *_by_label(
            PROVISIONAL_RATINGS, {name: one.provisional for name, one in counts.items()}
        ),
        *_by_label(
            SETTLED_RATINGS, {name: one.settled for name, one in counts.items()}
        ),
    ]


@collector(PLAYERS_TOTAL)
def read_players_total(now: datetime) -> Iterable[Reading]:
    from apps.players.models import Player

    return [Reading(PLAYERS_TOTAL.name, Player.objects.count())]


# The requests (#808), from what the web counts (config/request_counters.py)

# All staff see no count that is mostly sign-ins (OD32). So every total but
# that of the server errors leaves the sign-in area out.
COUNTED_AREAS: Final = tuple(area for area in Area if area is not Area.SIGN_IN)


def _web_metric(
    name: str,
    title: str,
    labels: Iterable[str],
    typical: float,
    *,
    cadence: Cadence = Cadence.HOUR,
    unit: Unit = Unit.COUNT,
    combine: Combine = Combine.TOTAL,
    seen_by: str = ALL_STAFF,
    ranking: bool = False,
) -> Metric:
    return Metric(
        name=name,
        title=title,
        unit=unit,
        cadence=cadence,
        combine=combine,
        seen_by=seen_by,
        typical=typical,
        labels=tuple(labels),
        ranking=ranking,
        finished=True,
    )


# An average, so that a step with a gap, or one that is not over, still shows
# the right number for each minute.
REQUESTS_BY_RESULT: Final = _web_metric(
    "requests_by_result",
    "Requests in 5 minutes by result, without sign-in",
    [result.value for result in request_counters.Result],
    40,
    cadence=Cadence.FIVE_MINUTES,
    combine=Combine.AVERAGE,
)
REQUEST_TIMES: Final = _web_metric(
    "request_times",
    "Requests by area and response time, without sign-in",
    [f"{area}.{label}" for area in COUNTED_AREAS for label in response_times.LABELS],
    3,
    cadence=Cadence.FIVE_MINUTES,
)
WEB_BUSY: Final = _web_metric(
    "web_busy",
    "How busy the web processes are",
    [""],
    10,
    cadence=Cadence.FIVE_MINUTES,
    unit=Unit.PERCENT,
    combine=Combine.AVERAGE,
)
WEB_AT_ONCE: Final = _web_metric(
    "web_at_once",
    "Most requests at once, and web processes",
    ["requests", "processes"],
    2,
    cadence=Cadence.FIVE_MINUTES,
    combine=Combine.HIGHEST,
)
# The counts behind p50 and p95 of the sign-in area.
SIGN_IN_TIMES: Final = _web_metric(
    "sign_in_times",
    "Sign-in requests by response time",
    response_times.LABELS,
    3,
    seen_by="accounts.view_user",
)
SERVER_ERRORS: Final = _web_metric(
    "server_errors", "Server errors by area", [area.value for area in Area], 0.2
)
RATE_LIMITED_ANSWERS: Final = _web_metric(
    "rate_limited_answers",
    "429 answers by area, without sign-in",
    [area.value for area in COUNTED_AREAS],
    0.5,
)
WEB_RESTARTS: Final = _web_metric(
    "web_restarts",
    "Restarts and timeouts of the web processes",
    ["restarts", "timeouts"],
    0.2,
)
OPERATION_ERRORS: Final = _web_metric(
    "operation_errors",
    "Server errors by operation",
    (*OPERATION_IDS, OTHER),
    0.01,
    ranking=True,
)
OPERATION_SLOW: Final = _web_metric(
    "operation_slow",
    "Slow requests by operation",
    (*OPERATION_IDS, OTHER),
    0.02,
    ranking=True,
)
PARTNER_ERRORS: Final = _web_metric(
    "partner_errors",
    "Refused partner requests by code",
    (*PARTNER_CODES, OTHER),
    0.3,
    ranking=True,
)
PARTNER_FIELD_ERRORS: Final = _web_metric(
    "partner_field_errors",
    "Refused fields of partner requests by code",
    (*PARTNER_FIELD_CODES, OTHER),
    0.1,
    ranking=True,
)
# Each hourly metric whose number is one counter for each label.
WEB_COUNTS: Final = (
    (SIGN_IN_TIMES, f"time:{Area.SIGN_IN}:"),
    (RATE_LIMITED_ANSWERS, "limited:"),
    (WEB_RESTARTS, ""),
    (OPERATION_ERRORS, "errors:"),
    (OPERATION_SLOW, "slow:"),
    (PARTNER_ERRORS, "partner:"),
    (PARTNER_FIELD_ERRORS, "partner_field:"),
)


def highest(counts: Mapping[str, int], word: str) -> int | None:
    """The highest number of ``<word>:<second>``, or None without one."""
    return max(
        (count for name, count in counts.items() if name.startswith(f"{word}:")),
        default=None,
    )


@collector(REQUESTS_BY_RESULT, REQUEST_TIMES, WEB_BUSY, WEB_AT_ONCE, database=False)
def read_requests(start: datetime) -> Iterable[Reading]:
    [window] = request_counters.read_counts([start.timestamp()])
    counts = Counter(window)
    # Without a look at any process nothing is known (OD23).
    if not counts["looks"]:
        return []
    at_once = {"requests": float(highest(counts, "on") or 0)}
    if processes := highest(counts, "up"):
        at_once["processes"] = processes
    return [
        *(
            Reading(
                REQUESTS_BY_RESULT.name,
                sum(counts[f"result:{area}:{result}"] for area in COUNTED_AREAS),
                result,
            )
            for result in REQUESTS_BY_RESULT.labels
        ),
        *(
            Reading(
                REQUEST_TIMES.name, counts[f"time:{area}:{label}"], f"{area}.{label}"
            )
            for area in COUNTED_AREAS
            for label in response_times.LABELS
        ),
        Reading(WEB_BUSY.name, 100 * counts["busy"] / counts["looks"]),
        *_by_label(WEB_AT_ONCE, at_once),
    ]


@collector(SERVER_ERRORS, *(metric for metric, _ in WEB_COUNTS), database=False)
def read_request_hour(start: datetime) -> Iterable[Reading]:
    windows = request_counters.read_counts(_windows(start))
    if not any(windows):
        return []
    # One lost window never hides the others (OD23).
    counts: Counter[str] = Counter()
    for window in windows:
        counts.update(window)
    return [
        *(
            Reading(SERVER_ERRORS.name, counts[f"result:{area}:5xx"], area)
            for area in SERVER_ERRORS.labels
        ),
        *(
            Reading(metric.name, counts[f"{prefix}{label}"], label)
            for metric, prefix in WEB_COUNTS
            for label in metric.labels
        ),
    ]


# Audit Events (#814)

VIEW_AUDIT_EVENTS: Final = "audit.view_auditevent"
AUDIT_EVENTS: Final = Metric(
    name="audit_events",
    title="Audit Events",
    unit=Unit.COUNT,
    cadence=Cadence.DAY,
    combine=Combine.TOTAL,
    seen_by=VIEW_AUDIT_EVENTS,
    typical=20,
    labels=tuple(map(str, AuditGroup)),
    finished=True,
)
AUDIT_ACTIONS: Final = Metric(
    name="audit_actions",
    title="Audit Events by action",
    unit=Unit.COUNT,
    cadence=Cadence.DAY,
    combine=Combine.TOTAL,
    seen_by=VIEW_AUDIT_EVENTS,
    # Most actions happen on few days.
    typical=0.5,
    labels=tuple(map(str, GROUPS)),
    ranking=True,
    finished=True,
)


@collector(AUDIT_EVENTS, AUDIT_ACTIONS)
def read_audit_events(day: datetime) -> Iterable[Reading]:
    """The events of one UTC day. Never select another column than the action
    and the time (OD7)."""
    from apps.audit.models import AuditEvent

    counted = (
        AuditEvent.objects.filter(
            created_at__gte=day,
            created_at__lt=day + Cadence.DAY.value,
            action__in=AUDIT_ACTIONS.labels,
        )
        .order_by()
        .values_list("action")
        .annotate(count=Count("*"))
    )
    actions: dict[str, int] = dict(counted)
    groups = dict.fromkeys(AUDIT_EVENTS.labels, 0)
    for action, group in GROUPS.items():
        groups[group] += actions.get(action, 0)
    return [*_by_label(AUDIT_EVENTS, groups), *_by_label(AUDIT_ACTIONS, actions)]


# The review queues (#814)


def _queue_metrics(
    name: str,
    title: str,
    unit: Unit,
    cadence: Cadence,
    combine: Combine,
    typical: float,
) -> dict[str, Metric]:
    """One metric for each queue, by the queue's slug. Its own permission guards
    it (OD26), so no metric holds two queues."""
    return {
        queue.slug: Metric(
            name=f"{queue.slug}_{name}",
            title=f"{queue.title}: {title}",
            unit=unit,
            cadence=cadence,
            combine=combine,
            seen_by=queue.seen_by,
            typical=typical,
        )
        for queue in QUEUES
    }


# Not finer than the hour: the time of a report could tell who sent it (OD8).
QUEUE_WAITING: Final = _queue_metrics(
    "waiting", "waiting", Unit.COUNT, Cadence.HOUR, Combine.HIGHEST, 3
)
QUEUE_OLDEST: Final = _queue_metrics(
    "oldest_age", "age of the oldest", Unit.SECONDS, Cadence.HOUR, Combine.HIGHEST, 9e4
)
QUEUE_CLOSED: Final = _queue_metrics(
    "closed", "closed in 30 days", Unit.COUNT, Cadence.DAY, Combine.LAST, 12
)
QUEUE_CLOSE_TIME: Final = _queue_metrics(
    "close_time", "median time to close", Unit.SECONDS, Cadence.DAY, Combine.LAST, 9e4
)
QUESTIONS_OVERDUE: Final = Metric(
    name=f"{MODERATOR_QUESTIONS.slug}_overdue",
    title=f"{MODERATOR_QUESTIONS.title}: overdue",
    unit=Unit.COUNT,
    cadence=Cadence.HOUR,
    combine=Combine.HIGHEST,
    seen_by=MODERATOR_QUESTIONS.seen_by,
    # Mostly 0. In made-up data a spike of a single hour must still reach 1.
    typical=1 / 3,
)


def _collect_queue(queue: ReviewQueue) -> None:
    """Collectors of its own, so a queue that cannot be read hides no other."""
    has_limit = queue is MODERATOR_QUESTIONS
    waiting, oldest = QUEUE_WAITING[queue.slug], QUEUE_OLDEST[queue.slug]
    closed, close_time = QUEUE_CLOSED[queue.slug], QUEUE_CLOSE_TIME[queue.slug]

    @collector(waiting, oldest, *([QUESTIONS_OVERDUE] if has_limit else []))
    def read_waiting(now: datetime) -> Iterable[Reading]:
        count, age = review_queues.waiting_and_oldest(queue, now)
        yield Reading(waiting.name, count)
        yield Reading(oldest.name, age)
        if has_limit:
            overdue = review_queues.overdue_questions(now)
            yield Reading(QUESTIONS_OVERDUE.name, overdue)

    @collector(closed, close_time)
    def read_closed(now: datetime) -> Iterable[Reading]:
        count, median = review_queues.closed_count_and_median(queue, now)
        yield Reading(closed.name, count)
        if median is not None:
            yield Reading(close_time.name, median)


for _queue in QUEUES:
    _collect_queue(_queue)


# Totals of records (#815)

VIEW_ACCOUNTS: Final = "accounts.view_user"
VIEW_PARTNER_APPS: Final = "partners.view_partnerapplication"
VIEW_PLAYERS: Final = "players.view_player"


def _total(
    name: str,
    title: str,
    cadence: Cadence,
    seen_by: str,
    typical: float,
    labels: tuple[str, ...] = ("",),
    *,
    combine: Combine = Combine.LAST,
    unit: Unit = Unit.COUNT,
) -> Metric:
    return Metric(
        name=name,
        title=title,
        unit=unit,
        cadence=cadence,
        combine=combine,
        seen_by=seen_by,
        typical=typical,
        labels=labels,
    )


# Weekly, because the difference between two daily totals would show the day on
# which somebody joined or left (OD8). That holds for each number that an Account
# deletion moves, up or down.
ACCOUNTS_TOTAL: Final = _total(
    "accounts_total", "Accounts", Cadence.WEEK, VIEW_ACCOUNTS, 900
)
NEW_ACCOUNTS: Final = _total(
    "new_accounts",
    "New Accounts in the week before",
    Cadence.WEEK,
    VIEW_ACCOUNTS,
    20,
    combine=Combine.TOTAL,
)
ACCOUNT_DELETIONS: Final = _total(
    "account_deletions",
    "Account deletions in the week before",
    Cadence.WEEK,
    VIEW_ACCOUNTS,
    2,
    combine=Combine.TOTAL,
)
LINKED_APPS_TOTAL: Final = _total(
    "linked_apps_total", "Linked apps", Cadence.WEEK, VIEW_PARTNER_APPS, 250
)
PROFILE_PICTURES_TOTAL: Final = _total(
    "profile_pictures_total", "Profile pictures", Cadence.WEEK, VIEW_PLAYERS, 300
)
ORGANIZERS_TOTAL: Final = _total(
    "organizers_total",
    "Organizers by verification state",
    Cadence.DAY,
    "clubs.view_organizer",
    12,
    ("verified", "in_trial", "unverified", "closed"),
)
CLUBS_TOTAL: Final = _total("clubs_total", "Clubs", Cadence.DAY, "clubs.view_club", 40)
EVENTS_TOTAL: Final = _total(
    "events_total", "Events", Cadence.DAY, "events.view_event", 60
)
# A deletion closes the open requests of the owner's apps.
PARTNER_APPS_TOTAL: Final = _total(
    "partner_apps_total",
    "Partner apps by review state",
    Cadence.WEEK,
    VIEW_PARTNER_APPS,
    4,
    ("not_requested", "requested", "approved", "suspended", "revoked"),
)
WEBHOOK_ENDPOINTS_TOTAL: Final = _total(
    "webhook_endpoints_total",
    "Webhook endpoints",
    Cadence.DAY,
    "webhooks.view_webhookendpoint",
    6,
)
# A deletion adds the picture of the player.
PICTURES_TO_DELETE: Final = _total(
    "pictures_to_delete",
    "Pictures waiting to be deleted",
    Cadence.WEEK,
    VIEW_PLAYERS,
    0.3,
)
# The one exception to the weekly rule (OD8, as amended). These two show that a
# build is stuck, and a deletion moves them only while its build still waits.
DATA_EXPORTS_WAITING: Final = _total(
    "data_exports_waiting",
    "Data exports waiting",
    Cadence.HOUR,
    VIEW_ACCOUNTS,
    0.3,
    combine=Combine.HIGHEST,
)
OLDEST_DATA_EXPORT_AGE: Final = _total(
    "oldest_data_export_age",
    "Age of the oldest waiting data export",
    Cadence.HOUR,
    VIEW_ACCOUNTS,
    20,
    combine=Combine.HIGHEST,
    unit=Unit.SECONDS,
)
TOTALS: Final = (
    ACCOUNTS_TOTAL,
    NEW_ACCOUNTS,
    ACCOUNT_DELETIONS,
    LINKED_APPS_TOTAL,
    PROFILE_PICTURES_TOTAL,
    ORGANIZERS_TOTAL,
    CLUBS_TOTAL,
    EVENTS_TOTAL,
    PARTNER_APPS_TOTAL,
    WEBHOOK_ENDPOINTS_TOTAL,
    PICTURES_TO_DELETE,
    DATA_EXPORTS_WAITING,
    OLDEST_DATA_EXPORT_AGE,
)


def _week_before(now: datetime) -> tuple[datetime, datetime]:
    """The start and the end of the last whole week. So a late run, or another
    try, counts the same days, whenever in its week it is."""
    end = floor(now, Cadence.WEEK.value)
    return end - Cadence.WEEK.value, end


@collector(ACCOUNTS_TOTAL)
def read_accounts(now: datetime) -> Iterable[Reading]:
    """Also those that staff deactivated, but no kept row of a deleted one."""
    from apps.accounts.deleted import is_deleted_account
    from apps.accounts.models import User

    accounts = User.objects.exclude(is_deleted_account())
    return [Reading(ACCOUNTS_TOTAL.name, accounts.count())]


@collector(NEW_ACCOUNTS)
def read_new_accounts(now: datetime) -> Iterable[Reading]:
    """Who joined and left in the same week is only in the deletions."""
    from apps.accounts.deleted import is_deleted_account
    from apps.accounts.models import User

    start, end = _week_before(now)
    joined = User.objects.exclude(is_deleted_account()).filter(
        date_joined__gte=start, date_joined__lt=end
    )
    return [Reading(NEW_ACCOUNTS.name, joined.count())]


@collector(ACCOUNT_DELETIONS)
def read_account_deletions(now: datetime) -> Iterable[Reading]:
    """One number for both actions, and never one for each (OD7). Without the
    second one, the totals of the Accounts would leave the removals of children
    as the rest. Only the action and the time are read."""
    from apps.audit.models import AuditAction, AuditEvent

    start, end = _week_before(now)
    deletions = AuditEvent.objects.filter(
        action__in=(AuditAction.ACCOUNT_DELETE, AuditAction.PLAYER_UNDERAGE_REMOVE),
        created_at__gte=start,
        created_at__lt=end,
    )
    return [Reading(ACCOUNT_DELETIONS.name, deletions.count())]


@collector(LINKED_APPS_TOTAL)
def read_linked_apps(now: datetime) -> Iterable[Reading]:
    """Each pair of an Account and an app once, though several tables may
    have it. An AI assistant's consent links nothing by itself, so it counts
    while it holds a live token or code (#944). A link that an Organizer
    made is not the player's."""
    from oauth2_provider.models import get_grant_model

    from apps.partners.models import LinkConsent
    from apps.partners.player_tokens import all_live_player_tokens
    from apps.platform_links.models import LinkSource, PlatformPlayerLink

    consents = (
        LinkConsent.objects.order_by()
        .filter(application__is_assistant=False)
        .values_list("account_id", "application_id")
    )
    tokens, codes = (
        rows.order_by()
        .filter(application__is_assistant=True)
        .values_list("user_id", "application_id")
        for rows in (
            all_live_player_tokens(now),
            get_grant_model().objects.filter(expires__gt=now),
        )
    )
    links = (
        PlatformPlayerLink.objects.order_by()
        .filter(source=LinkSource.OAUTH_LINKED)
        .values_list("player__account_id", "application_id")
    )
    return [
        Reading(LINKED_APPS_TOTAL.name, consents.union(tokens, codes, links).count())
    ]


@collector(PROFILE_PICTURES_TOTAL)
def read_profile_pictures(now: datetime) -> Iterable[Reading]:
    from apps.players.models import Player

    pictures = Player.objects.exclude(picture_key="")
    return [Reading(PROFILE_PICTURES_TOTAL.name, pictures.count())]


def _by_state(
    metric: Metric, model: type[Model], *states: When, default: str
) -> list[Reading]:
    """How many rows are in each state. The first that fits a row is its own, and
    a state without a row is 0."""
    counted = (
        model._default_manager.order_by()
        .values_list(Case(*states, default=Value(default)))
        .annotate(count=Count("*"))
    )
    return _by_label(metric, dict.fromkeys(metric.labels, 0) | dict(counted))


@collector(ORGANIZERS_TOTAL)
def read_organizers(now: datetime) -> Iterable[Reading]:
    from apps.clubs.models import Organizer

    verified = Q(verified_at__isnull=False)
    return _by_state(
        ORGANIZERS_TOTAL,
        Organizer,
        When(closed_at__isnull=False, then=Value("closed")),
        # As ``Organizer.in_trial``.
        When(verified, trial_ended_at__isnull=True, then=Value("in_trial")),
        When(verified, then=Value("verified")),
        default="unverified",
    )


@collector(PARTNER_APPS_TOTAL)
def read_partner_apps(now: datetime) -> Iterable[Reading]:
    from apps.partners.models import PartnerApplication

    return _by_state(
        PARTNER_APPS_TOTAL,
        PartnerApplication,
        When(revoked_at__isnull=False, then=Value("revoked")),
        When(suspended_at__isnull=False, then=Value("suspended")),
        When(approved_at__isnull=False, then=Value("approved")),
        When(production_requested_at__isnull=False, then=Value("requested")),
        default="not_requested",
    )


@collector(CLUBS_TOTAL)
def read_clubs(now: datetime) -> Iterable[Reading]:
    from apps.clubs.models import Club

    return [Reading(CLUBS_TOTAL.name, Club.objects.count())]


@collector(EVENTS_TOTAL)
def read_events(now: datetime) -> Iterable[Reading]:
    from apps.events.models import Event

    return [Reading(EVENTS_TOTAL.name, Event.objects.count())]


@collector(WEBHOOK_ENDPOINTS_TOTAL)
def read_webhook_endpoints(now: datetime) -> Iterable[Reading]:
    from apps.webhooks.models import WebhookEndpoint

    return [Reading(WEBHOOK_ENDPOINTS_TOTAL.name, WebhookEndpoint.objects.count())]


@collector(PICTURES_TO_DELETE)
def read_pictures_to_delete(now: datetime) -> Iterable[Reading]:
    """The pictures of Players and of Clubs alike."""
    from apps.players.models import PictureDeletion

    return [Reading(PICTURES_TO_DELETE.name, PictureDeletion.objects.count())]


@collector(DATA_EXPORTS_WAITING, OLDEST_DATA_EXPORT_AGE)
def read_data_exports(now: datetime) -> Iterable[Reading]:
    from apps.exports.models import DataExport, ExportStatus

    found = DataExport.objects.filter(status=ExportStatus.PENDING).aggregate(
        count=Count("*"), oldest=Min("requested_at")
    )
    oldest = found["oldest"]
    return [
        Reading(DATA_EXPORTS_WAITING.name, found["count"]),
        Reading(
            OLDEST_DATA_EXPORT_AGE.name, 0.0 if oldest is None else _age(oldest, now)
        ),
    ]


# Matches, uploads, and disputes (#813)

VIEW_MATCHES: Final = "matches.view_match"


def _match_metric(
    name: str,
    title: str,
    *,
    typical: float,
    cadence: Cadence = Cadence.DAY,
    combine: Combine = Combine.TOTAL,
    unit: Unit = Unit.COUNT,
    labels: tuple[str, ...] = ("",),
    ranking: bool = False,
) -> Metric:
    """A total counts whole days, or hours, that have ended."""
    return Metric(
        name=name,
        title=title,
        unit=unit,
        cadence=cadence,
        combine=combine,
        seen_by=VIEW_MATCHES,
        typical=typical,
        labels=labels,
        ranking=ranking,
        finished=combine is Combine.TOTAL,
    )


def _open_now(
    name: str, title: str, *, typical: float, labels: tuple[str, ...] = ("",)
) -> Metric:
    return _match_metric(
        name,
        title,
        typical=typical,
        cadence=Cadence.HOUR,
        combine=Combine.HIGHEST,
        labels=labels,
    )


def _oldest_now(name: str, title: str) -> Metric:
    return _match_metric(
        name,
        title,
        typical=9e4,
        cadence=Cadence.HOUR,
        combine=Combine.HIGHEST,
        unit=Unit.SECONDS,
    )


MATCHES_RECORDED: Final = _match_metric(
    "matches_recorded",
    "Matches recorded by source and format",
    typical=4,
    labels=match_records.KINDS,
)
COUNTED_BY_SOURCE: Final = _match_metric(
    "counted_matches_by_source",
    "Counted matches by source and format",
    typical=250,
    combine=Combine.LAST,
    labels=match_records.KINDS,
)
CONFIRM_TIMES: Final = _match_metric(
    "match_confirm_times",
    "Matches that their players confirmed, by how long that took",
    typical=1,
    labels=match_records.CONFIRM_LABELS,
)
UNUSUAL_FLAGS: Final = _match_metric(
    "unusual_flags",
    "Unusual submission flags by rule",
    typical=0.5,
    labels=match_records.FLAG_RULES,
)
RESULTS_FILES: Final = _match_metric(
    "results_files",
    "Results files received, processed, and failed",
    typical=2,
    labels=match_records.FILE_ENDS,
)
RESULTS_FILE_ERRORS: Final = _match_metric(
    "results_file_errors",
    "Failed results files by error code",
    # Higher than it will be, so that the one day that made-up history shows
    # for 24 hours has a failure: a ranking stores no zeros.
    typical=0.9,
    labels=match_records.FILE_ERRORS,
    ranking=True,
)
RESULTS_FILE_ROWS: Final = _match_metric(
    "results_file_rows",
    "Rows of results files by result",
    typical=30,
    labels=match_records.ROW_RESULTS,
)
RESULTS_FILE_TIMES: Final = _match_metric(
    "results_file_times",
    "Results files by how long they took to process",
    typical=0.5,
    labels=task_counters.WAIT_LABELS,
)
BULK_VOIDS_FINISHED: Final = _match_metric(
    "bulk_voids_finished", "Bulk voids finished", typical=0.2
)
# Without the disputed ones, which are ``OPEN_DISPUTES``.
MATCHES_BY_STATE: Final = _match_metric(
    "matches_by_state",
    "Matches in each state",
    typical=600,
    cadence=Cadence.HOUR,
    combine=Combine.LAST,
    labels=match_records.OTHER_STATES,
)
OPEN_DISPUTES: Final = _open_now("open_disputes", "Open disputes", typical=2)
OLDEST_DISPUTE: Final = _oldest_now("oldest_dispute_age", "Age of the oldest dispute")
HELD_MATCHES: Final = _open_now("held_matches", "Held matches", typical=3)
OLDEST_HOLD: Final = _oldest_now("oldest_hold_age", "Age of the oldest hold")
OPEN_VOID_DISPUTES: Final = _open_now(
    "open_void_disputes", "Voided matches with an open dispute", typical=1
)
OLDEST_VOID_DISPUTE: Final = _oldest_now(
    "oldest_void_dispute_age", "Age of the oldest dispute of a void"
)
BULK_VOIDS_OPEN: Final = _open_now(
    "bulk_voids_open",
    "Bulk voids that are not finished",
    typical=0.1,
    labels=match_records.OPEN_RUNS,
)
MATCHES_RECORDED_BY_HOUR: Final = _match_metric(
    "matches_recorded_by_hour",
    "Matches recorded in each hour",
    typical=1.5,
    cadence=Cadence.HOUR,
)


def _all_labels(metric: Metric, counts: Mapping[str, float]) -> list[Reading]:
    """A reading of each label, 0 for one that has no count."""
    return [
        Reading(metric.name, counts.get(label, 0), label) for label in metric.labels
    ]


def _in_ranges(
    metric: Metric, seconds: Iterable[float], bounds: Sequence[int]
) -> list[Reading]:
    """How many of the times fall in each range (OD30)."""
    return _all_labels(
        metric, Counter(response_times.label_for(one, bounds) for one in seconds)
    )


def _count_and_age(
    count: Metric, age: Metric, found: match_records.Open, now: datetime
) -> list[Reading]:
    """An age that no row tells is left out."""
    if not found.count:
        return [Reading(count.name, 0), Reading(age.name, 0)]
    ages = [] if found.oldest is None else [Reading(age.name, _age(found.oldest, now))]
    return [Reading(count.name, found.count), *ages]


@collector(MATCHES_RECORDED)
def read_matches_recorded(day: datetime) -> Iterable[Reading]:
    counts = match_records.recorded_by_kind(day, day + Cadence.DAY.value)
    return _all_labels(MATCHES_RECORDED, counts)


@collector(COUNTED_MATCHES, COUNTED_BY_SOURCE)
def read_counted_matches(now: datetime) -> Iterable[Reading]:
    """The total is the sum of the others, so the two always agree."""
    counts = match_records.counted_by_kind()
    return [
        Reading(COUNTED_MATCHES.name, sum(counts.values())),
        *_all_labels(COUNTED_BY_SOURCE, counts),
    ]


@collector(CONFIRM_TIMES)
def read_confirm_times(day: datetime) -> Iterable[Reading]:
    times = match_records.confirm_times(day, day + Cadence.DAY.value)
    return _in_ranges(CONFIRM_TIMES, times, match_records.CONFIRM_BOUNDS)


@collector(UNUSUAL_FLAGS)
def read_unusual_flags(day: datetime) -> Iterable[Reading]:
    counts = match_records.unusual_flags(day, day + Cadence.DAY.value)
    return _all_labels(UNUSUAL_FLAGS, counts)


@collector(RESULTS_FILES, RESULTS_FILE_ERRORS, RESULTS_FILE_ROWS, RESULTS_FILE_TIMES)
def read_results_files(day: datetime) -> Iterable[Reading]:
    found = match_records.results_files(day, day + Cadence.DAY.value)
    return [
        *_all_labels(RESULTS_FILES, found.ends),
        *_all_labels(RESULTS_FILE_ERRORS, found.errors),
        *_all_labels(RESULTS_FILE_ROWS, found.rows),
        *_in_ranges(RESULTS_FILE_TIMES, found.times, task_counters.WAIT_BOUNDS),
    ]


@collector(BULK_VOIDS_FINISHED)
def read_bulk_voids_finished(day: datetime) -> Iterable[Reading]:
    count = match_records.bulk_voids_finished(day, day + Cadence.DAY.value)
    return [Reading(BULK_VOIDS_FINISHED.name, count)]


@collector(MATCHES_BY_STATE, OPEN_DISPUTES, OLDEST_DISPUTE)
def read_match_states(now: datetime) -> Iterable[Reading]:
    states = match_records.matches_by_state()
    disputes = match_records.Open(
        states.get(match_records.DISPUTED, 0), match_records.oldest_dispute()
    )
    return [
        *_all_labels(MATCHES_BY_STATE, states),
        *_count_and_age(OPEN_DISPUTES, OLDEST_DISPUTE, disputes, now),
    ]


@collector(HELD_MATCHES, OLDEST_HOLD)
def read_held_matches(now: datetime) -> Iterable[Reading]:
    return _count_and_age(HELD_MATCHES, OLDEST_HOLD, match_records.held(), now)


@collector(OPEN_VOID_DISPUTES, OLDEST_VOID_DISPUTE)
def read_void_disputes(now: datetime) -> Iterable[Reading]:
    found = match_records.void_disputes()
    return _count_and_age(OPEN_VOID_DISPUTES, OLDEST_VOID_DISPUTE, found, now)


@collector(BULK_VOIDS_OPEN)
def read_open_bulk_voids(now: datetime) -> Iterable[Reading]:
    return _all_labels(BULK_VOIDS_OPEN, match_records.open_bulk_voids(now))


@collector(MATCHES_RECORDED_BY_HOUR)
def read_matches_of_an_hour(hour: datetime) -> Iterable[Reading]:
    count = match_records.recorded(hour, hour + Cadence.HOUR.value).count()
    return [Reading(MATCHES_RECORDED_BY_HOUR.name, count)]


# Emails, pushes, and webhooks (#811)

# The groups and the ends of emails, as ``config.delivery_counts`` stores them.
EMAIL_GROUPS: Final = {
    (group, end): f"{group}.{end}" for group in EmailGroup for end in EmailEnd
}


def _delivery_metric(
    name: str,
    title: str,
    *,
    typical: float,
    cadence: Cadence = Cadence.HOUR,
    combine: Combine = Combine.TOTAL,
    unit: Unit = Unit.COUNT,
    labels: Iterable[str] = ("",),
    seen_by: str = ALL_STAFF,
) -> Metric:
    """A total of OPEN, never of a recipient or a partner. Deliveries are hourly
    at the finest (OD8). A total counts whole hours or days that have ended."""
    return Metric(
        name=name,
        title=title,
        unit=unit,
        cadence=cadence,
        combine=combine,
        seen_by=seen_by,
        typical=typical,
        labels=tuple(labels),
        finished=combine is Combine.TOTAL,
    )


EMAILS_ENDED: Final = _delivery_metric(
    "emails_ended",
    "Emails sent, tried again, and given up",
    typical=3,
    labels=[end.value for end in EmailEnd],
)
EMAIL_SEND_WAITS: Final = _delivery_metric(
    "email_send_waits",
    "Sent emails by how long they waited",
    typical=1,
    labels=task_counters.WAIT_LABELS,
)
EMAILS_COUNTED_TODAY: Final = _delivery_metric(
    "emails_counted_today",
    "Emails that count toward the budget of the day",
    typical=30,
    combine=Combine.HIGHEST,
)
# The number of account emails follows the sign-ups (OD32).
EMAILS_BY_GROUP: Final = _delivery_metric(
    "emails_by_group",
    "Emails of each day by group",
    typical=8,
    cadence=Cadence.DAY,
    labels=EMAIL_GROUPS.values(),
    seen_by=VIEW_ACCOUNTS,
)
PUSHES_ENDED: Final = _delivery_metric(
    "pushes_ended",
    "Pushes sent, tried again, and given up, and expired subscriptions",
    typical=4,
    labels=[end.value for end in PushEnd],
)
WEBHOOK_TRIES: Final = _delivery_metric(
    "webhook_tries",
    "Webhook tries by result",
    typical=3,
    labels=delivery_records.TRY_RESULTS,
)
WEBHOOK_TRY_TIMES: Final = _delivery_metric(
    "webhook_try_times",
    "Answered webhook tries by response time",
    typical=2,
    labels=response_times.LABELS,
)
WEBHOOK_RETRIES: Final = _delivery_metric(
    "webhook_retries", "Webhook tries after the first", typical=2
)
WEBHOOK_EVENTS_LOST: Final = _delivery_metric(
    "webhook_events_lost",
    "Webhook events that OPEN stopped sending",
    typical=0.3,
    labels=delivery_records.LOST,
)
WEBHOOK_EVENTS_WAITING: Final = _delivery_metric(
    "webhook_events_waiting",
    "Webhook events waiting",
    typical=5,
    combine=Combine.HIGHEST,
)
OLDEST_WEBHOOK_WAIT: Final = _delivery_metric(
    "oldest_webhook_wait",
    "Longest time a due webhook event went without a try or a rest",
    typical=60,
    combine=Combine.HIGHEST,
    unit=Unit.SECONDS,
)
OLDEST_DUE_WEBHOOK_EVENT: Final = _delivery_metric(
    "oldest_due_webhook_event",
    "Time since the oldest due webhook event was due",
    typical=120,
    combine=Combine.HIGHEST,
    unit=Unit.SECONDS,
)
WEBHOOK_ENDPOINTS_IN_TROUBLE: Final = _delivery_metric(
    "webhook_endpoints_in_trouble",
    "Webhook endpoints that rest or fail",
    typical=1,
    combine=Combine.HIGHEST,
    labels=("resting", "failing"),
)
# These two have the permission of ``WEBHOOK_ENDPOINTS_TOTAL``. How many are on
# would tell that total with the numbers above. How many OPEN turned off, by day,
# would tell what the Activity tab reads from the Audit Events.
WEBHOOK_ENDPOINTS_TURNED_OFF: Final = _delivery_metric(
    "webhook_endpoints_turned_off",
    "Webhook endpoints turned off by OPEN",
    typical=1,
    cadence=Cadence.DAY,
    combine=Combine.LAST,
    seen_by=WEBHOOK_ENDPOINTS_TOTAL.seen_by,
)
WEBHOOK_ENDPOINTS_ON: Final = _delivery_metric(
    "webhook_endpoints_on",
    "Webhook endpoints that are on",
    typical=5,
    cadence=Cadence.DAY,
    combine=Combine.LAST,
    seen_by=WEBHOOK_ENDPOINTS_TOTAL.seen_by,
)


@collector(EMAILS_ENDED, EMAIL_SEND_WAITS, PUSHES_ENDED, database=False)
def read_deliveries(start: datetime) -> Iterable[Reading]:
    windows, counting = delivery_counts.read_counts(_windows(start))
    # An hour in which nothing was sent is zero when the email sweep marked it,
    # and else a gap (OD23).
    if not counting:
        return []
    counts: Counter[str] = Counter()
    for window in windows:
        counts.update(window)
    return [
        Reading(metric.name, counts[f"{kind}:{label}"], label)
        for metric, kind in (
            (EMAILS_ENDED, "email"),
            (EMAIL_SEND_WAITS, "email_wait"),
            (PUSHES_ENDED, "push"),
        )
        for label in metric.labels
    ]


@collector(EMAILS_BY_GROUP, database=False)
def read_emails_by_group(day: datetime) -> Iterable[Reading]:
    counts = delivery_counts.read_day(day.timestamp())
    if not counts:
        return []
    return [
        Reading(EMAILS_BY_GROUP.name, counts.get(f"{group}:{end}", 0), label)
        for (group, end), label in EMAIL_GROUPS.items()
    ]


@collector(EMAILS_COUNTED_TODAY, database=False)
def read_emails_counted_today(now: datetime) -> Iterable[Reading]:
    from apps.emails import budget

    return [Reading(EMAILS_COUNTED_TODAY.name, budget.count_today())]


@collector(WEBHOOK_TRIES, WEBHOOK_TRY_TIMES, WEBHOOK_RETRIES)
def read_webhook_tries(hour: datetime) -> Iterable[Reading]:
    found = delivery_records.webhook_tries(hour, hour + Cadence.HOUR.value)
    return [
        *_all_labels(WEBHOOK_TRIES, found.results),
        *_all_labels(WEBHOOK_TRY_TIMES, found.times),
        Reading(WEBHOOK_RETRIES.name, found.retries),
    ]


@collector(WEBHOOK_EVENTS_LOST)
def read_webhook_events_lost(hour: datetime) -> Iterable[Reading]:
    counts = delivery_records.lost_events(hour, hour + Cadence.HOUR.value)
    return _all_labels(WEBHOOK_EVENTS_LOST, counts)


@collector(WEBHOOK_EVENTS_WAITING, OLDEST_WEBHOOK_WAIT, OLDEST_DUE_WEBHOOK_EVENT)
def read_waiting_webhook_events(now: datetime) -> Iterable[Reading]:
    from apps.webhooks.status import due_waits

    waits = due_waits(now)
    return [
        Reading(WEBHOOK_EVENTS_WAITING.name, delivery_records.waiting_events()),
        Reading(OLDEST_WEBHOOK_WAIT.name, waits.untried.total_seconds()),
        Reading(OLDEST_DUE_WEBHOOK_EVENT.name, waits.oldest_due.total_seconds()),
    ]


@collector(WEBHOOK_ENDPOINTS_IN_TROUBLE)
def read_webhook_endpoints_in_trouble(now: datetime) -> Iterable[Reading]:
    found = delivery_records.endpoints(now)
    counts = {"resting": found.resting, "failing": found.failing}
    return _all_labels(WEBHOOK_ENDPOINTS_IN_TROUBLE, counts)


@collector(WEBHOOK_ENDPOINTS_TURNED_OFF, WEBHOOK_ENDPOINTS_ON)
def read_webhook_endpoints_by_state(now: datetime) -> Iterable[Reading]:
    found = delivery_records.endpoints(now)
    return [
        Reading(WEBHOOK_ENDPOINTS_TURNED_OFF.name, found.turned_off),
        Reading(WEBHOOK_ENDPOINTS_ON.name, found.on),
    ]
