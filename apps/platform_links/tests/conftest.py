"""Shared setup for the platform player ID link tests (#82). Made-up data only."""

from dataclasses import dataclass

import pytest

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.clubs.models import Organizer
from apps.clubs.tests.factories import OrganizerMemberFactory, verified_organizer
from apps.partners.models import PartnerApplication
from apps.partners.tests.factories import (
    OrganizerApplicationGrantFactory,
    PartnerApplicationFactory,
)
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory

# A made-up platform player ID.
PLATFORM_ID = "made-up-platform-7731"


@dataclass
class Setup:
    organizer: Organizer
    member: User
    application: PartnerApplication
    player: Player


def member_of(organizer: Organizer) -> User:
    account: User = UserFactory.create()
    OrganizerMemberFactory.create(organizer=organizer, account=account)
    return account


@pytest.fixture
def setup(db: None) -> Setup:
    """A verified Organizer with a member (MFA), an application it was
    granted, and an adult Player."""
    organizer = verified_organizer()
    application: PartnerApplication = PartnerApplicationFactory.create()
    OrganizerApplicationGrantFactory.create(
        organizer=organizer, application=application
    )
    return Setup(
        organizer=organizer,
        member=member_of(organizer),
        application=application,
        player=PlayerFactory.create(),
    )
