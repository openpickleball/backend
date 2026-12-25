"""Writing webhook events (#85, ADR 0135).

``record_match_event`` and ``record_rating_event`` are called from signal
receivers inside the transaction that made the change, so the event commits with
the change or not at all. Each writes one ``WebhookEvent`` row per endpoint
``apps.webhooks.recipients`` allows, and nothing for anyone else. The
endpoints of one application share one event ID and one body; another
application's event has its own ID, so two applications cannot match up
what they were sent.

The change holds locks by then (the match, or the player), so this waits
for as little as it can: it locks only the chosen endpoints, ``FOR KEY
SHARE`` in id order, and asks the rules again under that lock. An
endpoint cannot then be deleted before its event is written, which would
fail the whole change on the foreign key. Two changes never wait for each
other here, since the lock is shared. An update or a secret rotation of an
endpoint (``apps.webhooks.services``) takes a lock that does not conflict,
so neither side waits. An event written while its endpoint is being turned
off is dropped by the check before sending. A delete conflicts: it waits
for a change that wrote to the endpoint, a whole replay included, and a
change waits for a delete, which waits for nothing that change holds.

A waiting event can outlast what its application may read.
``recheck_event`` asks the rules again before it is sent.

``record_test_event`` writes a Webhook Test Event (#88, ADR 0138), only in
a sandbox and only because the partner asked: made-up data, for one
endpoint. From there it goes the way of every other event.

Each row queues one ``deliver_event`` task once the change commits. A
path that deletes several rows locks them in id order first
(``delete_events``), or skips the locked ones (the sweep), so two of them
never deadlock.
"""

import logging
from collections.abc import Callable, Collection, Iterable
from datetime import timedelta
from functools import partial
from typing import Final, Protocol
from uuid import UUID, uuid4

from django.conf import settings
from django.db import connection, transaction
from django.db.models import QuerySet
from django.utils import timezone
from kombu.exceptions import OperationalError
from pydantic import BaseModel

from apps.matches.models import Match
from apps.partners.models import PartnerApplication
from apps.players.models import Player
from apps.ratings.models import RatingHistory, RatingState
from apps.ratings.stats import SHARED_KEYS
from apps.sandbox.checks import in_sandbox
from apps.webhooks.models import (
    WebhookDelivery,
    WebhookEndpoint,
    WebhookEvent,
    WebhookEventType,
)
from apps.webhooks.payloads import (
    event_payload,
    rating_shown_changed,
    rating_updated_data,
)
from apps.webhooks.recipients import (
    event_still_allowed,
    match_recipients,
    rating_match_code,
    rating_recipients,
)
from apps.webhooks.sample_events import sample_data

logger = logging.getLogger(__name__)

# How many events, or tries left over, the sweep deletes in one transaction.
SWEEP_BATCH: Final = 1000


# The data of one event, and the match it names.
type _Content = tuple[BaseModel, Match | None]


class _Recipients(Protocol):
    def __call__(
        self, *, endpoint_ids: Collection[int] | None = None
    ) -> list[WebhookEndpoint]: ...


def record_match_event(
    event_type: WebhookEventType, match: Match, data: BaseModel
) -> None:
    """Write ``event_type`` about ``match`` for the application that
    submitted it. ``match`` is the stored state after the change."""

    def recipients(
        *, endpoint_ids: Collection[int] | None = None
    ) -> list[WebhookEndpoint]:
        return match_recipients(event_type, match, endpoint_ids=endpoint_ids)

    _record(event_type, recipients, lambda application: (data, match))


def record_rating_event(
    history: RatingHistory,
    previous: RatingState | None,
    state: RatingState | None,
) -> None:
    """Write ``rating.updated`` for one rating change, for the applications
    linked to the player (``apps.ratings.signals`` says what each argument
    is).

    Nothing, and no query, for a doubles category, which names the gender
    division (ADR 0086), and for a change of no value the event shows. A
    replay rewrites every rating, so without that rule each one would send
    an event for every player.
    """
    if history.rating_format not in SHARED_KEYS:
        return
    if not rating_shown_changed(previous, state):
        return
    player_id = history.player_id

    def recipients(
        *, endpoint_ids: Collection[int] | None = None
    ) -> list[WebhookEndpoint]:
        return rating_recipients(player_id, endpoint_ids=endpoint_ids)

    def content_for(application: PartnerApplication) -> _Content:
        code = rating_match_code(application, history.match)
        data = rating_updated_data(history, previous, state, match=code)
        return data, None if code is None else history.match

    _record(
        WebhookEventType.RATING_UPDATED,
        recipients,
        content_for,
        player=history.player,
    )


def _record(
    event_type: WebhookEventType,
    recipients: _Recipients,
    content_for: Callable[[PartnerApplication], _Content],
    *,
    player: Player | None = None,
) -> None:
    """Write one row per endpoint ``recipients`` gives, before and after
    the endpoints are locked. ``content_for`` gives an application's data
    and the match that data names, if any."""
    found = recipients()
    if not found:
        return
    endpoint_ids = [endpoint.pk for endpoint in found]
    _hold_endpoints(endpoint_ids)
    created_at = timezone.now()
    bodies: dict[int, tuple[UUID, dict[str, object], Match | None]] = {}
    events = []
    for endpoint in recipients(endpoint_ids=endpoint_ids):
        application = endpoint.application
        if application.pk not in bodies:
            event_id = uuid4()
            data, match = content_for(application)
            bodies[application.pk] = (
                event_id,
                event_payload(event_id, event_type, created_at, data),
                match,
            )
        event_id, payload, match = bodies[application.pk]
        events.append(
            WebhookEvent(
                event_id=event_id,
                endpoint=endpoint,
                event_type=event_type,
                payload=payload,
                match=match,
                player=player,
                created_at=created_at,
            )
        )
    for event in WebhookEvent.objects.bulk_create(events):
        # Not robust: a robust callback would swallow an eager task's error
        # in tests, and log its text.
        transaction.on_commit(partial(_enqueue, event.pk))


def record_test_event(
    endpoint: WebhookEndpoint, event_type: WebhookEventType
) -> WebhookEvent:
    """Write one Webhook Test Event for ``endpoint`` and queue it on
    commit. Call it in a transaction that holds the endpoint, which must be
    on and have asked for ``event_type`` (``services.send_test_event``)."""
    if not in_sandbox():
        raise RuntimeError("Webhook Test Events exist only in a sandbox.")
    event_id = uuid4()
    created_at = timezone.now()
    event = WebhookEvent.objects.create(
        event_id=event_id,
        endpoint=endpoint,
        event_type=event_type,
        payload=event_payload(
            event_id, event_type, created_at, sample_data(event_type), test=True
        ),
        created_at=created_at,
        is_test=True,
    )
    transaction.on_commit(partial(_enqueue, event.pk))
    return event


def _enqueue(event_id: int) -> None:
    """Queue the event's task. A broker error (an outage) is logged by row
    id and class only, and the change stays committed. The row stays due
    too, and ``delivery.queue_due_events`` queues it again."""
    from apps.webhooks.tasks import deliver_event

    try:
        deliver_event.delay(event_id)
    except (OperationalError, OSError) as exc:
        logger.error(
            "Could not queue webhook event %s (%s).", event_id, type(exc).__name__
        )


def recheck_event(event_id: int) -> bool:
    """Ask the rules again about one waiting event: True when it may go.

    ``delivery`` calls it before every try to send an event, and then reads
    the body from the row, never from a copy loaded before. It deletes an
    event whose endpoint may no longer have it. It keeps a rating event
    whose application may no longer read the match behind the change, since
    the rating is still the application's to know, but takes the match out
    of the stored body (``rating_match_code``, the rule that put it in).
    That is the one change a stored body ever gets. False for a deleted or
    missing event. It locks only the event's row, until its transaction
    ends.
    """
    with transaction.atomic():
        event = (
            WebhookEvent.objects.select_for_update(of=("self",))
            .select_related("match", "endpoint__application")
            .filter(pk=event_id)
            .first()
        )
        if event is None:
            return False
        if not event_still_allowed(event):
            event.delete()
            logger.info("Webhook event %s dropped: no longer allowed.", event_id)
            return False
        if (
            event.player_id is not None
            and event.match is not None
            and rating_match_code(event.endpoint.application, event.match) is None
        ):
            event.payload["data"]["match"] = None
            event.match = None
            event.save(update_fields=["payload", "match"])
        return True


def delete_events(events: "QuerySet[WebhookEvent]") -> None:
    """Delete ``events``, locked in id order, and the record of each try to
    send them (#86). Call it in the caller's transaction."""
    _delete_locked(
        list(
            events.select_for_update(of=("self",))
            .order_by("pk")
            .values_list("pk", flat=True)
        )
    )


def _delete_locked(event_ids: list[int]) -> None:
    """Delete these events, which the caller locked, and their tries. A try
    is recorded under the event's lock too (``delivery``), so it cannot be
    written meanwhile."""
    WebhookDelivery.objects.filter(webhook_event__in=event_ids).delete()
    WebhookEvent.objects.filter(pk__in=event_ids).delete()


def delete_events_for_player(player_id: int) -> None:
    """Delete the player's rating events and their tries (Account deletion,
    ADR 0048). Call it under the Player lock."""
    delete_events(WebhookEvent.objects.filter(player_id=player_id))


def sweep_events() -> int:
    """Delete every event older than ``WEBHOOK_EVENT_RETENTION_DAYS`` with
    its tries, and then the tries that old whose event was dropped before
    (``recheck_event``). Returns how many events. It works in batches and
    skips a row another transaction holds, which the next run finds
    again."""
    cutoff = timezone.now() - timedelta(days=settings.WEBHOOK_EVENT_RETENTION_DAYS)
    old = WebhookEvent.objects.filter(created_at__lt=cutoff)
    deleted = 0
    while True:
        with transaction.atomic():
            ids = list(
                old.select_for_update(skip_locked=True)
                .order_by("pk")
                .values_list("pk", flat=True)[:SWEEP_BATCH]
            )
            _delete_locked(ids)
        deleted += len(ids)
        if len(ids) < SWEEP_BATCH:
            break
    left_over = WebhookDelivery.objects.filter(
        webhook_event__isnull=True, started_at__lt=cutoff
    )
    while True:
        with transaction.atomic():
            ids = list(
                left_over.select_for_update(skip_locked=True)
                .order_by("pk")
                .values_list("pk", flat=True)[:SWEEP_BATCH]
            )
            WebhookDelivery.objects.filter(pk__in=ids).delete()
        if len(ids) < SWEEP_BATCH:
            return deleted


def _hold_endpoints(endpoint_ids: Iterable[int]) -> None:
    """Lock the endpoint rows ``FOR KEY SHARE`` in id order until the
    transaction ends. Django has no share modes, so this is raw SQL on the
    model's own table, with the ids as a parameter."""
    table = connection.ops.quote_name(WebhookEndpoint._meta.db_table)
    with connection.cursor() as cursor:
        cursor.execute(
            f"SELECT 1 FROM {table} WHERE id = ANY(%s) ORDER BY id FOR KEY SHARE",  # noqa: S608 - table name from the model, the list is a parameter
            [list(endpoint_ids)],
        )
