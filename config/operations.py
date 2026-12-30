"""The checks behind the staff Operations pages in the admin (#141, #806).

They read whether ratings, replays, moderation, and background work are
keeping up. ``apps.operations.tabs`` shows them, and
``apps.operations.collectors`` stores some of them over time. They read
only, and they hold no personal data: times, counts, versions, and
fingerprints, never a name, an address, or an OPEN Code.

Each check (each value with its own query or broker call) runs on its own
through ``run_check()``: a check that raises shows "unavailable", and the log
gets the check's name and the exception class only, never its text
(driver and broker errors name hosts and ports), as ``config/health.py``
does. Database checks run each in their own transaction with a
``SET LOCAL statement_timeout``, so a slow query fails only its check.
The broker calls use short socket timeouts and no kombu connection
retries. The broker transport (``config/valkey_transport.py``) retries a
reset once, at once, on the commands on the channel's sync pool: the queue
lengths, and the inspection's broadcast publish and the setup and cleanup
of its reply queue. The channel's opening PING and the reply reads are
never retried, and no timeout is. The worker inspection waits at most
``INSPECT_TIMEOUT_SECONDS``.
The worker heartbeat (#66) is read from the cache, where the
``config.heartbeat`` task stores it every 5 minutes.
"""

import logging
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import wraps
from typing import Any

from django.conf import settings
from django.core.cache import cache
from django.db import connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.db.models import Count, Max, Min, Q, QuerySet
from django.utils import timezone
from kombu import Connection

from apps.clubs.models import OrganizerRereview, OrganizerVerificationQuestion
from apps.emails.models import QueuedEmail
from apps.matches.admin import disputed_or_held
from apps.matches.models import OFFICIAL_RATING_FORMATS, Match, RatingFormat
from apps.operations.thresholds import HEARTBEAT_LATE_AFTER
from apps.partners.models import ApplicationReview
from apps.ratings.engine_adapter import live_config, snapshot_considered_match_ids
from apps.ratings.models import EngineSnapshot, RatingHistory, RatingReplay, RatingState
from config.celery import HEARTBEAT_CACHE_KEY
from config.celery import app as celery_app

logger = logging.getLogger(__name__)

# How long one database check may run before Postgres cancels it.
OPERATIONS_CHECK_TIMEOUT_MS = 2000
# The broker's connect and read timeouts, in seconds.
BROKER_TIMEOUT_SECONDS = 2
# How long the worker inspection waits for replies, in seconds.
INSPECT_TIMEOUT_SECONDS = 1.0
REPLAYS_SHOWN = 10


@dataclass(frozen=True)
class Check[T]:
    """One check's result: its value, or unavailable (``ok`` False)."""

    value: T | None
    ok: bool


@dataclass(frozen=True)
class FormatCount:
    label: str
    count: int


@dataclass(frozen=True)
class ReplayRow:
    created_at: datetime
    as_of: Any
    config_version: str
    config_fingerprint: str
    duration: timedelta | None

    @property
    def duration_text(self) -> str:
        if self.duration is None:
            return "not recorded"
        return f"{self.duration.total_seconds():.2f} s"


@dataclass(frozen=True)
class EmailOutbox:
    waiting: int
    oldest: datetime | None


@dataclass(frozen=True)
class WorkerHeartbeat:
    at: datetime
    late: bool


def run_check[T](name: str, fn: Callable[[], T]) -> Check[T]:
    """Run one check. Any failure means unavailable, never an error page."""
    try:
        value = fn()
    except Exception as exc:  # Any failure shows unavailable.
        logger.warning("Operations check %s failed: %s", name, type(exc).__name__)
        return Check(value=None, ok=False)
    return Check(value=value, ok=True)


def db_check[T](fn: Callable[[], T]) -> Callable[[], T]:
    """``fn`` in its own transaction, under the statement timeout.

    ``SET LOCAL`` lasts until the transaction ends, so it is safe behind a
    pool in transaction mode (ADR 0038). Inside an outer transaction (a
    test) ``atomic()`` is a savepoint, and a failed query rolls back only
    this check.
    """

    @wraps(fn)
    def run() -> T:
        with transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute(
                    f"SET LOCAL statement_timeout = {int(OPERATIONS_CHECK_TIMEOUT_MS)}"
                )
            return fn()

    return run


# Ratings


def _latest_rating_change() -> datetime | None:
    latest: datetime | None = RatingHistory.objects.aggregate(latest=Max("created_at"))[
        "latest"
    ]
    return latest


def _oldest_unrated_match() -> datetime | None:
    """When the oldest counted Match the stored snapshot has not considered
    was recorded, or None when it has considered every one.

    A Match counts as considered once the engine snapshot for the loaded
    config processed or reserved it. With no row for that config (a new
    config after an engine upgrade), no counted Match is considered yet.
    """
    row = EngineSnapshot.objects.filter(
        parameter_fingerprint=live_config().parameter_fingerprint
    ).first()
    considered = snapshot_considered_match_ids(None if row is None else row.snapshot)
    oldest: datetime | None = (
        Match.objects.counted()
        .exclude(public_code__in=considered)
        .order_by("created_at", "pk")
        .values_list("created_at", flat=True)
        .first()
    )
    return oldest


def _provisional_ratings() -> tuple[FormatCount, ...]:
    """In singles and in doubles only. A count in a doubles category would
    split players by gender division (ADR 0165, OD6)."""
    rows = (
        RatingState.objects.filter(
            Q(calculated_as_of__isnull=True)
            | Q(live_updates_since_recalculation__gt=0),
            rating_format__in=OFFICIAL_RATING_FORMATS,
        )
        .values("rating_format")
        .annotate(count=Count("pk"))
        .order_by("rating_format")
    )
    labels = dict(RatingFormat.choices)
    return tuple(
        FormatCount(
            label=str(labels.get(row["rating_format"], row["rating_format"])),
            count=row["count"],
        )
        for row in rows
        if row["count"]
    )


# Replays


def _recent_replays() -> tuple[ReplayRow, ...]:
    return tuple(
        ReplayRow(
            created_at=replay.created_at,
            as_of=replay.as_of,
            config_version=replay.config_version,
            config_fingerprint=replay.config_fingerprint,
            duration=replay.duration,
        )
        for replay in RatingReplay.objects.order_by("-created_at", "-id")[
            :REPLAYS_SHOWN
        ]
    )


# Moderation


def _disputed_or_held_count() -> int:
    """What the match admin's "Disputed or held" filter shows."""
    return disputed_or_held(Match.objects.all()).count()


def _open_questions() -> QuerySet[OrganizerVerificationQuestion]:
    return OrganizerVerificationQuestion.objects.filter(
        answered_at__isnull=True, request__closed_at__isnull=True
    )


def _open_question_count() -> int:
    """Unanswered Moderator Questions on open verification requests."""
    return _open_questions().count()


def _overdue_question_count() -> int:
    """Open questions past ``ORGANIZER_VERIFICATION_REQUEST_DAYS``: the
    daily task closes their requests on its next run."""
    days: int = settings.ORGANIZER_VERIFICATION_REQUEST_DAYS
    return (
        _open_questions()
        .filter(asked_at__lte=timezone.now() - timedelta(days=days))
        .count()
    )


def _open_rereview_count() -> int:
    """Verified Organizers waiting in the re-review queue."""
    return OrganizerRereview.objects.filter(closed_at__isnull=True).count()


def _open_app_review_count() -> int:
    """Partner Applications waiting in the app review queue."""
    return ApplicationReview.objects.filter(closed_at__isnull=True).count()


# Background work


def email_outbox() -> EmailOutbox:
    totals = QueuedEmail.objects.aggregate(
        waiting=Count("pk"), oldest=Min("created_at")
    )
    return EmailOutbox(waiting=totals["waiting"], oldest=totals["oldest"])


def _read_heartbeat() -> object:
    return cache.get(HEARTBEAT_CACHE_KEY)


def worker_heartbeat() -> WorkerHeartbeat | None:
    """When a worker last ran the heartbeat task, or None when none has
    (or the 7-day cache entry expired)."""
    return parse_heartbeat(_read_heartbeat())


def parse_heartbeat(value: object) -> WorkerHeartbeat | None:
    """What the cache holds under the heartbeat's key, checked."""
    if value is None:
        return None
    if not isinstance(value, datetime) or timezone.is_naive(value):
        raise TypeError("the stored heartbeat is not an aware datetime")
    return WorkerHeartbeat(at=value, late=timezone.now() - value > HEARTBEAT_LATE_AFTER)


def _queue_names() -> tuple[str, ...]:
    """The four queues, as settings declare them (static, so it cannot fail)."""
    return tuple(str(queue.name) for queue in settings.CELERY_TASK_QUEUES)


def _broker_connection() -> Connection:
    """A broker connection that gives up fast: short socket timeouts and no
    kombu connection retries. The settings' transport and its options still
    apply: the transport retries a reset once, at once, on the commands on
    the channel's sync pool: the queue lengths, and the inspection's
    broadcast publish and the setup and cleanup of its reply queue. The
    channel's opening PING and the reply reads are never retried, and no
    timeout is."""
    conn: Connection = celery_app.connection_for_read(
        connect_timeout=BROKER_TIMEOUT_SECONDS,
        transport_options={
            "socket_timeout": BROKER_TIMEOUT_SECONDS,
            "socket_connect_timeout": BROKER_TIMEOUT_SECONDS,
            "max_retries": 0,
        },
    )
    return conn


def _no_retries(conn: Connection) -> None:
    """Make ``conn.ensure`` (which kombu's publish calls, with no limit of
    its own) give up at the first connection error instead of retrying."""
    ensure = conn.ensure

    def ensure_once(obj: Any, fun: Any, **options: Any) -> Any:
        options["max_retries"] = 0
        return ensure(obj, fun, **options)

    conn.ensure = ensure_once  # type: ignore[method-assign,assignment]


def broker_queue_sizes() -> Mapping[str, int]:
    """How many tasks wait in each queue.

    On the Redis transport a passive declare raises for an empty queue
    (there is no key), so this declares each queue on the default channel,
    which writes nothing to Redis and returns the message count (the
    lengths of the queue's list keys). Nothing is bound or published.
    """
    with _broker_connection() as conn:
        conn.ensure_connection(max_retries=0)
        # kombu's stubs type it as StdChannel, which lacks queue_declare.
        channel: Any = conn.default_channel
        return {
            name: int(channel.queue_declare(queue=name, passive=False).message_count)
            for name in _queue_names()
        }


def _worker_queues() -> tuple[tuple[str, ...], ...]:
    """The queues each worker that answered consumes, without its name.

    A worker's name holds its host, so it only orders the workers here and
    goes no further (OD3).
    """
    return _queues_by_worker(_worker_replies())


def _consuming_queues() -> frozenset[str]:
    """The queues at least one worker consumes; empty when no worker replies."""
    return frozenset(name for queues in _worker_queues() for name in queues)


def _worker_replies() -> object:
    """Every worker's answer to the question which queues it consumes.

    The inspection broadcasts Celery's ``active_queues`` control message
    and waits ``INSPECT_TIMEOUT_SECONDS`` for replies. It changes no
    application data: it only creates and deletes its reply queue's binding.

    It publishes and reads only on the bounded connection. Celery's
    ``inspect(connection=...)`` reads replies there but publishes through
    the app's producer pool, whose connection has no socket timeout and
    retries without limit. So this uses a copy of Celery's control
    mailbox bound to the connection, with no producer pool: kombu then
    publishes with a producer on the connection's own channel.
    """
    with _broker_connection() as conn:
        conn.ensure_connection(max_retries=0)
        _no_retries(conn)
        # Celery's stubs leave out Control.mailbox (a kombu Mailbox).
        control: Any = celery_app.control
        mailbox = control.mailbox(conn)
        mailbox.producer_pool = None
        replies: object = mailbox._broadcast(
            "active_queues",
            arguments={},
            reply=True,
            timeout=INSPECT_TIMEOUT_SECONDS,
            channel=conn.default_channel,
        )
    return replies


def _queues_by_worker(replies: object) -> tuple[tuple[str, ...], ...]:
    """The queue names in the workers' ``active_queues`` replies: a list of
    ``{worker: [queue, ...]}`` mappings, one per worker that answered. In
    the order of the workers' names, so "worker 1" stays the same one."""
    found: dict[str, set[str]] = {}
    for reply in replies if isinstance(replies, list) else ():
        if not isinstance(reply, Mapping):
            continue
        for worker, queues in reply.items():
            if not isinstance(queues, list):
                continue
            names = found.setdefault(str(worker), set())
            for queue in queues:
                name = queue.get("name") if isinstance(queue, Mapping) else None
                if isinstance(name, str):
                    names.add(name)
    return tuple(tuple(sorted(found[worker])) for worker in sorted(found))


# The release


_SERVER_VERSION = re.compile(r"[0-9]+(\.[0-9]+){1,2}")


def valkey_version() -> str:
    """The version of the broker's Valkey, which is the cache's too.

    ``INFO`` also gives hosts and paths, so this keeps the version alone, and
    only when it is shaped like one.
    """
    with _broker_connection() as conn:
        conn.ensure_connection(max_retries=0)
        channel: Any = conn.default_channel
        info = channel.client.info("server")
    # The client reads a version of two numbers as a float.
    version = str(info.get("valkey_version") or info.get("redis_version"))
    if not _SERVER_VERSION.fullmatch(version):
        raise ValueError("no version in the answer")
    return version


def unapplied_migrations() -> int:
    """How many migrations of this release the database does not have.

    It loads every migration file, so call it through ``kept_check()``.
    """
    executor = MigrationExecutor(connection)
    return len(executor.migration_plan(executor.loader.graph.leaf_nodes()))
