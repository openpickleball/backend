"""Writing webhook events (#85, ADR 0135).

``record_match_event`` and ``record_rating_event`` are called from signal
receivers inside the transaction that made the change, so the event commits with the change
or not at all. It writes one ``WebhookEvent`` row per endpoint
``apps.webhooks.recipients`` allows, and nothing for anyone else. The
endpoints of one application share one event ID and one body; another
application's event has its own ID, so two applications cannot match up
what they were sent.

The change holds locks by then (the match, or the player), so this waits
for as little as it can: it locks only the chosen endpoints, ``FOR KEY
SHARE`` in id order, and asks the rules again under that lock. An
endpoint cannot then be deleted before its event is written, which would
fail the whole change on the foreign key. Two changes never wait for each
other here, since the lock is shared. They wait for an endpoint's owner
changing it (``apps.webhooks.services``), who holds it and waits for
nothing a change holds.
"""

from collections.abc import Callable, Collection, Iterable
from typing import Protocol
from uuid import UUID, uuid4

from django.db import connection
from django.utils import timezone
from pydantic import BaseModel

from apps.matches.models import Match
from apps.partners.models import PartnerApplication
from apps.players.models import Player
from apps.ratings.models import RatingHistory, RatingState
from apps.ratings.stats import SHARED_KEYS
from apps.webhooks.models import WebhookEndpoint, WebhookEvent, WebhookEventType
from apps.webhooks.payloads import (
    RatingUpdatedData,
    event_payload,
    rating_shown_changed,
    rating_updated_data,
)
from apps.webhooks.recipients import (
    match_recipients,
    rating_match_code,
    rating_recipients,
)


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

    _record(event_type, recipients, lambda application: data, match=match)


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

    def data_for(application: PartnerApplication) -> RatingUpdatedData:
        return rating_updated_data(
            history,
            previous,
            state,
            match=rating_match_code(application, history.match),
        )

    _record(
        WebhookEventType.RATING_UPDATED, recipients, data_for, player=history.player
    )


def _record(
    event_type: WebhookEventType,
    recipients: _Recipients,
    data_for: Callable[[PartnerApplication], BaseModel],
    *,
    match: Match | None = None,
    player: Player | None = None,
) -> None:
    """Write one row per endpoint ``recipients`` gives, before and after
    the endpoints are locked."""
    found = recipients()
    if not found:
        return
    endpoint_ids = [endpoint.pk for endpoint in found]
    _hold_endpoints(endpoint_ids)
    created_at = timezone.now()
    bodies: dict[int, tuple[UUID, dict[str, object]]] = {}
    events = []
    for endpoint in recipients(endpoint_ids=endpoint_ids):
        application = endpoint.application
        if application.pk not in bodies:
            event_id = uuid4()
            bodies[application.pk] = (
                event_id,
                event_payload(event_id, event_type, created_at, data_for(application)),
            )
        event_id, payload = bodies[application.pk]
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
    WebhookEvent.objects.bulk_create(events)


def _hold_endpoints(endpoint_ids: Iterable[int]) -> None:
    """Lock the endpoint rows ``FOR KEY SHARE`` in id order until the
    transaction ends. Django has no share modes, so this is raw SQL on the
    model's own table, with the ids as a parameter."""
    table = connection.ops.quote_name(WebhookEndpoint._meta.db_table)
    with connection.cursor() as cursor:
        cursor.execute(
            f"SELECT 1 FROM {table} WHERE id = ANY(%s) ORDER BY id FOR KEY SHARE",
            [list(endpoint_ids)],
        )
