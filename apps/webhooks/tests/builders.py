"""Builders for the webhook event tests (#85, #86, #87). Made-up data only."""

from dataclasses import dataclass
from datetime import timedelta
from uuid import uuid4

from django.utils import timezone

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.clubs.models import Organizer
from apps.clubs.tests.factories import OrganizerMemberFactory, verified_organizer
from apps.matches.tests.factories import MatchFactory
from apps.partners.models import PartnerApplication
from apps.partners.tests.factories import (
    OrganizerApplicationGrantFactory,
    approved_application,
)
from apps.platform_links import services as links
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory
from apps.webhooks.models import (
    WebhookEndpoint,
    WebhookEvent,
    WebhookEventStatus,
    WebhookEventType,
)
from apps.webhooks.outbox import record_test_event
from apps.webhooks.tests.factories import WebhookEndpointFactory, WebhookEventFactory

# A marker: no event body and no log line may hold it.
PLATFORM_ID = "made-up-platform-id-marker"


def endpoint_for(
    application: PartnerApplication,
    *events: WebhookEventType,
) -> WebhookEndpoint:
    """An active endpoint of ``application``, for every type by default."""
    endpoint: WebhookEndpoint = WebhookEndpointFactory.create(
        application=application, events=list(events or WebhookEventType)
    )
    return endpoint


def link_player(application: PartnerApplication, player: Player) -> None:
    """``player``'s own link with ``application`` (Log in with OPEN)."""
    links.link_by_player_token(
        application, player.account, f"{PLATFORM_ID}-{player.pk}"
    )


def match_event(endpoint: WebhookEndpoint | None = None) -> WebhookEvent:
    """A waiting event its application may have, for ``endpoint`` or a new
    one: a confirmed match of its own."""
    endpoint = endpoint or endpoint_for(approved_application())
    event_id = uuid4()
    event: WebhookEvent = WebhookEventFactory.create(
        event_id=event_id,
        endpoint=endpoint,
        match=MatchFactory.create(
            submitted_by_user=None, submitted_by_application=endpoint.application
        ),
        payload={"id": str(event_id), "data": {"status": "confirmed"}},
    )
    return event


def rating_event(endpoint: WebhookEndpoint | None = None) -> WebhookEvent:
    """A waiting rating event of a new player linked to the application."""
    endpoint = endpoint or endpoint_for(approved_application())
    player = PlayerFactory.create()
    link_player(endpoint.application, player)
    event_id = uuid4()
    event: WebhookEvent = WebhookEventFactory.create(
        event_id=event_id,
        endpoint=endpoint,
        event_type=WebhookEventType.RATING_UPDATED,
        player=player,
        match=None,
        payload={
            "id": str(event_id),
            "data": {"player": player.public_code, "rating": 3.5, "match": None},
        },
    )
    return event


def make_due(event: WebhookEvent) -> None:
    """Let the wait after a failed try, and the endpoint's rest, pass."""
    past = timezone.now() - timedelta(seconds=1)
    WebhookEvent.objects.filter(pk=event.pk, status=WebhookEventStatus.PENDING).update(
        next_attempt_at=past
    )
    WebhookEndpoint.objects.filter(
        pk=event.endpoint_id, resting_until__isnull=False
    ).update(resting_until=past)


def lost_events(
    endpoint: WebhookEndpoint,
    count: int,
    *,
    status: WebhookEventStatus = WebhookEventStatus.FAILED,
    attempts: int = 1,
    ended_ago: timedelta = timedelta(days=1),
) -> list[WebhookEvent]:
    """Events of ``endpoint`` that ended without delivery: the last one
    ``ended_ago``, and the others at the same time of up to three days in a
    row, so they fall on three dates whatever the time is now."""
    now = timezone.now()
    events: list[WebhookEvent] = [
        WebhookEventFactory.create(
            endpoint=endpoint,
            status=status,
            attempts=attempts,
            next_attempt_at=None,
            finished_at=now - ended_ago - timedelta(days=number % 3),
        )
        for number in range(count)
    ]
    return events


def failing_event(*, hours: float = 73, lost: int = 4) -> WebhookEvent:
    """A waiting event of an endpoint that has failed for ``hours`` and
    lost ``lost`` events meanwhile, one, two, and three days ago. With the
    defaults, one more lost event turns the endpoint off."""
    event = match_event()
    event.endpoint.failing_since = timezone.now() - timedelta(hours=hours)
    event.endpoint.save(update_fields=["failing_since"])
    lost_events(event.endpoint, lost)
    return event


@dataclass
class OrganizerLink:
    """An Organizer's link of ``player`` with an application it granted."""

    organizer: Organizer
    member: User
    application: PartnerApplication
    player: Player

    def create(self) -> None:
        links.create_link(
            self.member,
            self.organizer.pk,
            client_id=self.application.client_id,
            platform_player_id=PLATFORM_ID,
            player_code=self.player.public_code,
        )

    def confirm(self) -> None:
        links.confirm_link(
            self.member,
            self.organizer.pk,
            client_id=self.application.client_id,
            player_code=self.player.public_code,
            platform_player_id=PLATFORM_ID,
        )


def organizer_link(player: Player) -> OrganizerLink:
    """The parties of an Organizer's link; nothing is linked yet."""
    organizer = verified_organizer()
    member: User = UserFactory.create()
    OrganizerMemberFactory.create(organizer=organizer, account=member)
    application = approved_application()
    OrganizerApplicationGrantFactory.create(
        organizer=organizer, application=application
    )
    return OrganizerLink(organizer, member, application, player)


def sample_event(
    endpoint: WebhookEndpoint | None = None,
    event_type: WebhookEventType = WebhookEventType.MATCH_CONFIRMED,
) -> WebhookEvent:
    """A waiting Webhook Test Event (#88). Call it in a sandbox."""
    return record_test_event(
        endpoint or endpoint_for(approved_application()), event_type
    )
