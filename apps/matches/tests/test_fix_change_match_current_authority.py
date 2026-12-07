"""An application changes a match it submitted only while it still acts
for the Event's verified Organizer (#231, ADR 0118 amending ADR 0021).

Removing an Organizer Application Grant, or unverifying the Organizer,
must end the application's right to edit or void the matches it
submitted for that Organizer's Events. ``can_change_match`` used to
check only that the application submitted the match. Made-up data only.
"""

from datetime import date

import pytest

from apps.clubs.services import unverify_organizer
from apps.clubs.tests.factories import verified_organizer
from apps.events.models import Event
from apps.events.tests.factories import EventFactory
from apps.matches.models import Match, MatchFormat
from apps.matches.permissions import can_change_match
from apps.matches.services import record_match
from apps.partners.models import OrganizerApplicationGrant, PartnerApplication
from apps.partners.tests.factories import (
    OrganizerApplicationGrantFactory,
    approved_application,
)
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db


@pytest.fixture
def event() -> Event:
    made: Event = EventFactory.create(organizer=verified_organizer())
    return made


@pytest.fixture
def application(event: Event) -> PartnerApplication:
    granted = approved_application()
    OrganizerApplicationGrantFactory.create(
        organizer=event.organizer, application=granted
    )
    return granted


@pytest.fixture
def match(event: Event, application: PartnerApplication) -> Match:
    return record_match(
        format=MatchFormat.SINGLES,
        team_a=[PlayerFactory.create()],
        team_b=[PlayerFactory.create()],
        games=((11, 7),),
        played_on=date(2026, 6, 1),
        submitted_by_application=application,
        event=event,
    ).match


def test_the_application_changes_its_match_while_granted(
    application: PartnerApplication, match: Match
) -> None:
    assert can_change_match(application, match)


def test_the_application_cannot_change_its_match_after_the_grant_is_removed(
    application: PartnerApplication, match: Match
) -> None:
    OrganizerApplicationGrant.objects.filter(application=application).delete()

    assert not can_change_match(application, match)


def test_the_application_cannot_change_its_match_once_the_organizer_is_unverified(
    event: Event, application: PartnerApplication, match: Match
) -> None:
    verifier = event.organizer.verified_by
    assert verifier is not None
    unverify_organizer(event.organizer, actor=verifier)

    assert not can_change_match(application, match)
