"""Sending webhook events (#86, ADR 0136).

Postgres says what is due, never the broker: the waits between tries
reach twelve hours, and the broker gives a message that waits more than an
hour to a second worker. ``deliver`` makes one try, in three steps:

1. **Claim**, one short transaction. It locks the endpoint and the event,
   asks the sharing rules again (``outbox.recheck_event``), and only then
   reads the body, the URL, and the secrets. It counts the try, writes its
   ``WebhookDelivery``, and moves the event's due time to the end of a
   lease (``WEBHOOK_LEASE_SECONDS``), so no other run sends it meanwhile.
2. **Send**, with no transaction and no lock: a slow receiver must never
   hold a row that a match, a rating, or a deletion needs.
3. **Record**, a second short transaction: the answer, and when the event
   is due again.

A worker killed in between leaves the lease. It runs out, and the event is
sent again with the same event ID, so a receiver can get an event twice.

Locks: the endpoint, then the event, then its deliveries. The claim waits
for none of them. It holds the endpoint ``FOR KEY SHARE``, which only a
delete of the endpoint conflicts with, and leaves an event another
transaction holds for the next run. The record holds the endpoint ``FOR NO
KEY UPDATE``, which a change that writes an event does not conflict with.

One worker process serves every partner, so an application gets only
``WEBHOOK_APPLICATION_SECONDS_PER_MINUTE`` of it, all its endpoints
together, and an endpoint rests after a failure. An event that waits for
either stays due and uses up no try.

An endpoint that takes nothing for ``WEBHOOK_DISABLE_AFTER_HOURS`` and
loses events on several days is turned off (#87, ADR 0137), only here, in
the record of a failed try. The record reads the application without a
lock: the services lock it before the endpoint.

``queue_due_events`` runs each minute and queues what is due: an event
whose wait is over, whose lease ran out, or whose queue message was lost.

Never log a URL, a host, a secret, a signature, or a body: only the
event's row id, the number of the try, and a status code or a kind of
error.
"""

import logging
import random
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from enum import StrEnum
from typing import Any, Final

from celery.exceptions import SoftTimeLimitExceeded
from django.conf import settings
from django.db import connection, transaction
from django.db.models import (
    Count,
    DateTimeField,
    ExpressionWrapper,
    F,
    OuterRef,
    Q,
    QuerySet,
    Subquery,
    Sum,
    Value,
    Window,
)
from django.db.models.functions import RowNumber, TruncDate
from django.utils import timezone
from kombu.exceptions import OperationalError

from apps.outbound_http.client import (
    DestinationRefused,
    OutboundRequestFailed,
    OutboundResponse,
    RefusalReason,
    request,
)
from apps.webhooks.models import (
    DeliveryError,
    WebhookDelivery,
    WebhookEndpoint,
    WebhookEvent,
    WebhookEventStatus,
)
from apps.webhooks.outbox import recheck_event
from apps.webhooks.services import signing_secrets, turn_off_failing
from apps.webhooks.signing import SignedRequest, signed_request

logger = logging.getLogger(__name__)

# Answers below 500 that can be different later.
_RETRY_STATUSES: Final = frozenset({408, 425, 429})
_JITTER: Final = 0.25
# One Retry-After rests a whole endpoint for an hour at most.
_REST_FROM_RETRY_AFTER_MAX: Final = timedelta(hours=1)
# Failures in a row are counted up to here: far past the longest rest, and
# far below what the column can hold.
_FAILURES_COUNTED: Final = 1000
# A new event has a message of its own, so only one this old without a try
# lost it.
_OWN_MESSAGE: Final = timedelta(minutes=2)
# How long a message of the minute's run lives. The next run queues the
# event again, so a busy worker never collects copies.
_MESSAGE_SECONDS: Final = 55
# How many old events are marked expired in one transaction.
EXPIRE_BATCH: Final = 1000
# Longer than any number of seconds or HTTP date.
_RETRY_AFTER_LENGTH: Final = 40


class Outcome(StrEnum):
    """What a try means for its event."""

    DELIVERED = "delivered"
    RETRY = "retry"
    FAILED = "failed"


@dataclass(frozen=True)
class _Try:
    """One claimed try. The repr never shows where it goes or what it says."""

    event_id: int
    endpoint_id: int
    delivery_id: int
    number: int
    url: str = field(repr=False)
    signed: SignedRequest = field(repr=False)


@dataclass(frozen=True)
class _Answer:
    """What came back: a status code, or the kind of error."""

    outcome: Outcome
    status_code: int | None = None
    error: str = ""
    retry_after: timedelta = timedelta(0)


def deliver(event_id: int) -> None:
    """Try once to send the event with this row id, if it is due. Safe to
    run twice, at once too: only one run claims it."""
    claimed = _claim(event_id)
    if claimed is None:
        return
    started = time.monotonic()
    answer = _send(claimed)
    _record(claimed, answer, duration=time.monotonic() - started)
    logger.info(
        "Webhook event %s try %s: %s (%s).",
        claimed.event_id,
        claimed.number,
        answer.outcome,
        answer.status_code or answer.error,
    )


def due_events(now: datetime) -> "QuerySet[WebhookEvent]":
    """The pending events that are due and whose endpoint is not resting.

    An event with no try yet is always due. Its time was written by another
    process, whose clock can be a little ahead of this one.
    """
    return _ready(now).filter(
        Q(endpoint__resting_until__isnull=True) | Q(endpoint__resting_until__lte=now)
    )


def _ready(now: datetime) -> "QuerySet[WebhookEvent]":
    """The pending events that no wait and no running try holds back."""
    return WebhookEvent.objects.filter(
        Q(attempts=0) | Q(next_attempt_at__lte=now),
        status=WebhookEventStatus.PENDING,
    )


def queue_due_events() -> None:
    """Queue ``deliver_event`` for what is due, and mark the events that
    are too old to send as expired.

    The endpoints take turns: first the longest due event of each, then the
    second of each, up to ``WEBHOOK_DISPATCH_PER_ENDPOINT`` each and
    ``WEBHOOK_DISPATCH_TOTAL`` in all. Within a turn the application tried
    longest ago goes first, then its endpoint tried longest ago. So neither
    a backlog nor a set of slow endpoints keeps another partner's event
    back run after run. A broker error ends the run; the next one finds the
    same events."""
    from apps.webhooks.tasks import deliver_event

    now = timezone.now()
    _expire_old_events(now)
    # Through each endpoint, so every read is one step in an index.
    application_tried = (
        WebhookEndpoint.objects.filter(application=OuterRef("endpoint__application_id"))
        .annotate(tried_at=Subquery(_last_tried("pk")))
        .order_by(F("tried_at").desc(nulls_last=True))
        .values("tried_at")[:1]
    )
    due = (
        due_events(now)
        .filter(Q(attempts__gt=0) | Q(created_at__lte=now - _OWN_MESSAGE))
        .annotate(
            place=Window(
                RowNumber(),
                partition_by=F("endpoint_id"),
                order_by=[F("next_attempt_at").asc(), F("pk").asc()],
            )
        )
        .filter(place__lte=settings.WEBHOOK_DISPATCH_PER_ENDPOINT)
        .order_by(
            "place",
            Subquery(application_tried).asc(nulls_first=True),
            Subquery(_last_tried("endpoint_id")).asc(nulls_first=True),
            "next_attempt_at",
            "pk",
        )
        .values_list("pk", flat=True)[: settings.WEBHOOK_DISPATCH_TOTAL]
    )
    for event_id in list(due):
        try:
            deliver_event.apply_async((event_id,), expires=_MESSAGE_SECONDS)
        except (OperationalError, OSError) as exc:
            logger.error("Could not queue due webhook events (%s).", type(exc).__name__)
            return


def _last_tried(endpoint: str) -> "QuerySet[WebhookDelivery, Any]":
    """When the latest try to the outer row's ``endpoint`` started."""
    return (
        WebhookDelivery.objects.filter(endpoint=OuterRef(endpoint))
        .order_by("-started_at")
        .values("started_at")[:1]
    )


def _expire_old_events(now: datetime) -> None:
    """Mark the events past ``WEBHOOK_SEND_WINDOW_HOURS`` as expired, in
    batches, resting endpoints' included. An event another transaction
    holds is left for the next run, so this never waits for a deletion."""
    old = _ready(now).filter(
        created_at__lte=now - timedelta(hours=settings.WEBHOOK_SEND_WINDOW_HOURS)
    )
    while True:
        with transaction.atomic():
            ids = list(
                old.select_for_update(skip_locked=True)
                .order_by("pk")
                .values_list("pk", flat=True)[:EXPIRE_BATCH]
            )
            _interrupt_open_tries(ids)
            WebhookEvent.objects.filter(pk__in=ids).update(
                status=WebhookEventStatus.EXPIRED,
                next_attempt_at=None,
                finished_at=now,
            )
        if len(ids) < EXPIRE_BATCH:
            return


def _interrupt_open_tries(event_ids: list[int]) -> None:
    """Give the tries that have no result an end. Call it with the events
    locked and their leases over: the worker that made them was killed."""
    WebhookDelivery.objects.filter(
        webhook_event__in=event_ids, status_code__isnull=True, error=""
    ).update(error=DeliveryError.INTERRUPTED)


def _claim(event_id: int) -> _Try | None:
    """Take the event for one try, or None when there is nothing to send.
    See the module docstring."""
    now = timezone.now()
    endpoint_id = (
        due_events(now).filter(pk=event_id).values_list("endpoint_id", flat=True)
    ).first()
    if endpoint_id is None:
        return None
    with transaction.atomic():
        if not _hold_endpoint(endpoint_id):
            return None
        # Again under the locks. An event another transaction holds is
        # being sent or deleted, and stays due if it is neither. Read the
        # row, never exists(), which forgets ``of`` and locks the endpoint.
        found = (
            due_events(now)
            .select_for_update(of=("self",), skip_locked=True)
            .filter(pk=event_id)
            .values_list("pk", flat=True)
        )
        if not list(found):
            return None
        # A try without a result whose lease ended: its worker was killed.
        _interrupt_open_tries([event_id])
        if not recheck_event(event_id):
            return None
        # Read only now: the check can change the body.
        event = WebhookEvent.objects.select_related("endpoint").get(pk=event_id)
        window = timedelta(hours=settings.WEBHOOK_SEND_WINDOW_HOURS)
        if event.created_at <= now - window:
            _finish(event, WebhookEventStatus.EXPIRED)
            return None
        if event.attempts >= settings.WEBHOOK_MAX_ATTEMPTS:
            _finish(event, WebhookEventStatus.FAILED)
            return None
        if _used_its_minute(event.endpoint.application_id, now):
            return None
        event.attempts += 1
        event.next_attempt_at = now + timedelta(seconds=settings.WEBHOOK_LEASE_SECONDS)
        event.save(update_fields=["attempts", "next_attempt_at"])
        started = WebhookDelivery.objects.create(
            webhook_event=event,
            event_id=event.event_id,
            endpoint=event.endpoint,
            event_type=event.event_type,
            attempt=event.attempts,
            started_at=now,
        )
        return _Try(
            event_id=event.pk,
            endpoint_id=endpoint_id,
            delivery_id=started.pk,
            number=event.attempts,
            url=event.endpoint.url,
            signed=signed_request(
                event.event_id,
                event.payload,
                signing_secrets(event.endpoint, at=now),
                at=now,
            ),
        )


def _hold_endpoint(endpoint_id: int) -> bool:
    """Lock the endpoint's row ``FOR KEY SHARE`` until the transaction
    ends, or False when it is being deleted or is gone. Django has no share
    modes, so this is raw SQL on the model's own table."""
    table = connection.ops.quote_name(WebhookEndpoint._meta.db_table)
    with connection.cursor() as cursor:
        cursor.execute(
            f"SELECT 1 FROM {table} WHERE id = %s FOR KEY SHARE SKIP LOCKED",  # noqa: S608 - table name from the model, value is a parameter
            [endpoint_id],
        )
        return cursor.fetchone() is not None


def _used_its_minute(application_id: int, now: datetime) -> bool:
    """Whether the tries that ended in the last minute, to all of the
    application's endpoints, took its share of the worker's time."""
    ended_at = ExpressionWrapper(
        F("started_at") + F("duration_ms") * Value(timedelta(milliseconds=1)),
        output_field=DateTimeField(),
    )
    minute_ago = now - timedelta(minutes=1)
    spent = (
        WebhookDelivery.objects.filter(
            endpoint__application=application_id,
            # No try lasts as long as a lease. This is for the index.
            started_at__gt=minute_ago
            - timedelta(seconds=settings.WEBHOOK_LEASE_SECONDS),
        )
        .annotate(ended_at=ended_at)
        .filter(ended_at__gt=minute_ago)
        .aggregate(spent=Sum("duration_ms"))["spent"]
    )
    return (spent or 0) >= settings.WEBHOOK_APPLICATION_SECONDS_PER_MINUTE * 1000


def _post(url: str, headers: Mapping[str, str], body: bytes) -> OutboundResponse:
    """The one request (a seam tests replace). The answer is its status, so
    the body is never read: a long or slow one would otherwise turn a
    success into an error, and send the event again. In a sandbox the
    receiver may be the partner's own machine (ADR 0138)."""
    return request(
        "POST",
        url,
        headers=headers,
        body=body,
        read_body=False,
        allow_sandbox_receiver=True,
    )


def _send(claimed: _Try) -> _Answer:
    """Send the request and say what its answer means."""
    try:
        response = _post(claimed.url, claimed.signed.headers, claimed.signed.body)
    except OutboundRequestFailed as failed:
        return _Answer(Outcome.RETRY, error=DeliveryError(failed.reason.value))
    except SoftTimeLimitExceeded:
        return _Answer(Outcome.RETRY, error=DeliveryError.TIMEOUT)
    except DestinationRefused as refused:
        if refused.reason == RefusalReason.DNS:
            return _Answer(Outcome.RETRY, error=DeliveryError.DNS)
        return _Answer(Outcome.FAILED, error=DeliveryError.REFUSED)
    except ValueError:
        return _Answer(Outcome.FAILED, error=DeliveryError.REFUSED)
    status = response.status
    if 200 <= status < 300:
        return _Answer(Outcome.DELIVERED, status_code=status)
    if status >= 500 or status in _RETRY_STATUSES:
        return _Answer(
            Outcome.RETRY,
            status_code=status,
            retry_after=_retry_after(response.headers.get("retry-after", "")),
        )
    if status < 200:
        return _Answer(Outcome.RETRY, status_code=status)
    # A redirect is never followed, and the same request would get the same
    # refusal.
    return _Answer(Outcome.FAILED, status_code=status)


def _record(claimed: _Try, answer: _Answer, *, duration: float) -> None:
    """Store the answer. Anything may have changed during the request: a
    deleted endpoint or event leaves nothing to write, and never gets a new
    row."""
    turned_off = False
    with transaction.atomic():
        endpoint = (
            WebhookEndpoint.objects.select_for_update(no_key=True)
            .filter(pk=claimed.endpoint_id)
            .first()
        )
        if endpoint is None:
            return
        event = (
            WebhookEvent.objects.select_for_update().filter(pk=claimed.event_id).first()
        )
        WebhookDelivery.objects.filter(pk=claimed.delivery_id).update(
            duration_ms=round(duration * 1000),
            status_code=answer.status_code,
            error=answer.error,
        )
        now = timezone.now()
        if event is not None:
            _apply_to_event(event, claimed, answer, now)
        # An answer from a URL the application has since replaced says
        # nothing about the new one.
        if endpoint.url == claimed.url:
            _apply_to_endpoint(endpoint, answer, now)
            if answer.outcome != Outcome.DELIVERED:
                turned_off = _turn_off_if_failing(endpoint, now)
    if turned_off:
        logger.warning(
            "Webhook event %s try %s: OPEN turned its endpoint off.",
            claimed.event_id,
            claimed.number,
        )


def _apply_to_event(
    event: WebhookEvent, claimed: _Try, answer: _Answer, now: datetime
) -> None:
    """Deliver, end, or delay the event. A success always counts. A failure
    counts only while this is the event's latest try: after a lease that
    ended, a later try decides."""
    if answer.outcome == Outcome.DELIVERED:
        if event.status != WebhookEventStatus.DELIVERED:
            _finish(event, WebhookEventStatus.DELIVERED)
        return
    if event.status != WebhookEventStatus.PENDING or event.attempts != claimed.number:
        return
    if (
        answer.outcome == Outcome.FAILED
        or event.attempts >= settings.WEBHOOK_MAX_ATTEMPTS
    ):
        _finish(event, WebhookEventStatus.FAILED)
        return
    wait = max(_retry_wait(claimed.number), answer.retry_after)
    event.next_attempt_at = now + wait
    event.save(update_fields=["next_attempt_at"])


def _apply_to_endpoint(
    endpoint: WebhookEndpoint, answer: _Answer, now: datetime
) -> None:
    """Store what the answer says of the endpoint: how long it rests, and
    since when it fails (#87)."""
    fields = ["resting_until", "failures_in_a_row", "failing_since"]
    before = [getattr(endpoint, name) for name in fields]
    _apply_to_rest(endpoint, answer, now)
    if answer.outcome == Outcome.DELIVERED:
        endpoint.failing_since = None
    elif endpoint.failing_since is None:
        endpoint.failing_since = now
    if [getattr(endpoint, name) for name in fields] != before:
        endpoint.save(update_fields=fields)


def _apply_to_rest(endpoint: WebhookEndpoint, answer: _Answer, now: datetime) -> None:
    """Let an endpoint that gave no useful answer rest, longer each time in
    a row. One that answered, even with a refusal, works."""
    if answer.outcome == Outcome.RETRY:
        doubled = 60 * 2 ** min(endpoint.failures_in_a_row, 10)
        rest = timedelta(seconds=min(doubled, settings.WEBHOOK_REST_MAX_SECONDS))
        asked = min(answer.retry_after, _REST_FROM_RETRY_AFTER_MAX)
        endpoint.resting_until = now + max(rest, asked)
        endpoint.failures_in_a_row = min(
            endpoint.failures_in_a_row + 1, _FAILURES_COUNTED
        )
    elif answer.status_code is not None:
        endpoint.resting_until = None
        endpoint.failures_in_a_row = 0
    # Else OPEN refused the URL, so nothing is known of the receiver.


def _turn_off_if_failing(endpoint: WebhookEndpoint, now: datetime) -> bool:
    """Turn the endpoint off when it has failed for long enough and lost
    enough events, the one this try ended included. Returns whether it did.

    Enough is a number of events and a number of days (UTC) they ended on.
    A short outage can fail any number of events, and the time since it
    runs on while no event comes, since only a 2xx ends it. One event OPEN
    cannot deliver says little about an endpoint that gets few. The events
    are counted last, so a usual failure costs no query.
    """
    since = endpoint.failing_since
    if (
        since is None
        or not endpoint.is_active
        or now - since < timedelta(hours=settings.WEBHOOK_DISABLE_AFTER_HOURS)
        or not endpoint.application.is_approved
    ):
        return False
    lost = WebhookEvent.objects.filter(
        endpoint=endpoint,
        status__in=[WebhookEventStatus.FAILED, WebhookEventStatus.EXPIRED],
        # OPEN never tried the others: it was down.
        attempts__gt=0,
        finished_at__gte=since,
    ).aggregate(
        events=Count("pk"),
        days=Count(TruncDate("finished_at", tzinfo=UTC), distinct=True),
    )
    if (
        lost["events"] < settings.WEBHOOK_DISABLE_AFTER_FAILED_EVENTS
        or lost["days"] < settings.WEBHOOK_DISABLE_AFTER_DAYS_WITH_LOST_EVENTS
    ):
        return False
    turn_off_failing(endpoint, failed_events=lost["events"], now=now)
    return True


def _finish(event: WebhookEvent, status: WebhookEventStatus) -> None:
    """Store that the event will not be sent again."""
    event.status = status
    event.next_attempt_at = None
    event.finished_at = timezone.now()
    event.save(update_fields=["status", "next_attempt_at", "finished_at"])


def _jitter() -> float:
    """The random part of a wait, so a receiver that was down does not get
    everything at once when it is back."""
    return random.uniform(0, _JITTER)  # noqa: S311 - retry jitter, not a secret


def _retry_wait(number: int) -> timedelta:
    """The wait after failed try ``number``: each longer than the one
    before, up to ``WEBHOOK_RETRY_MAX_SECONDS`` and the random part."""
    seconds = min(
        settings.WEBHOOK_RETRY_BASE_SECONDS
        * settings.WEBHOOK_RETRY_FACTOR ** (number - 1),
        settings.WEBHOOK_RETRY_MAX_SECONDS,
    )
    return timedelta(seconds=seconds * (1 + _jitter()))


def _retry_after(value: str) -> timedelta:
    """How long the receiver asked OPEN to wait, in seconds or as a date,
    up to ``WEBHOOK_RETRY_MAX_SECONDS``. Zero for anything else."""
    longest = timedelta(seconds=settings.WEBHOOK_RETRY_MAX_SECONDS)
    value = value.strip()
    if len(value) > _RETRY_AFTER_LENGTH:
        return timedelta(0)
    if value.isascii() and value.isdigit():
        return timedelta(seconds=min(int(value), settings.WEBHOOK_RETRY_MAX_SECONDS))
    try:
        until = parsedate_to_datetime(value)
        asked = until.astimezone(timezone.get_current_timezone()) - timezone.now()
    except (ValueError, TypeError, OverflowError):
        return timedelta(0)
    return min(max(asked, timedelta(0)), longest)
