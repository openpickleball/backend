"""Builders for the webhook event tests (#85). Made-up data only."""

from dataclasses import dataclass

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.clubs.models import Organizer
from apps.clubs.tests.factories import OrganizerMemberFactory, verified_organizer
from apps.partners.models import PartnerApplication
from apps.partners.tests.factories import (
    OrganizerApplicationGrantFactory,
    approved_application,
)
from apps.platform_links import services as links
from apps.players.models import Player
from apps.webhooks.models import WebhookEndpoint, WebhookEventType
from apps.webhooks.tests.factories import WebhookEndpointFactory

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
