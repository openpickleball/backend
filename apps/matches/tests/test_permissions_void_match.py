"""Who may void one match that is not disputed (#33).

``can_void_match`` is the rule the partner DELETE uses through
``workflow.void_match``: the approved application that submitted the
match while it still acts for the Event's verified Organizer, or a member
of that Organizer whose Player is not in the match's correction chain.
Made-up data only.
"""

from datetime import date

import pytest

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.clubs.services import unverify_organizer
from apps.clubs.tests.factories import OrganizerMemberFactory, verified_organizer
from apps.events.models import Event
from apps.events.tests.factories import EventFactory
from apps.matches.models import Match, MatchFormat
from apps.matches.permissions import can_void_match
from apps.matches.services import record_match
from apps.matches.tests.factories import MatchFactory
from apps.partners.models import OrganizerApplicationGrant, PartnerApplication
from apps.partners.tests.factories import (
    OrganizerApplicationGrantFactory,
    approved_application,
)
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

PLAYED_ON = date(2026, 6, 1)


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
def players() -> list[Player]:
    return [PlayerFactory.create() for _ in range(2)]


def _record(
    event: Event,
    players: list[Player],
    *,
    application: PartnerApplication | None = None,
    submitter: User | None = None,
) -> Match:
    return record_match(
        format=MatchFormat.SINGLES,
        team_a=players[:1],
        team_b=players[1:],
        games=((11, 7),),
        played_on=PLAYED_ON,
        submitted_by_application=application,
        submitted_by_user=submitter,
        event=event,
    ).match


def _member(event: Event, account: User | None = None) -> User:
    member: User = account or UserFactory.create()
    OrganizerMemberFactory.create(organizer=event.organizer, account=member)
    return member


def test_the_submitting_application_with_a_grant_may_void(
    event: Event, application: PartnerApplication, players: list[Player]
) -> None:
    match = _record(event, players, application=application)

    assert can_void_match(application, match)


def test_another_application_may_not_void(
    event: Event, application: PartnerApplication, players: list[Player]
) -> None:
    match = _record(event, players, application=application)
    other = approved_application()
    OrganizerApplicationGrantFactory.create(
        organizer=event.organizer, application=other
    )

    assert not can_void_match(other, match)


def test_the_application_may_not_void_after_its_grant_is_removed(
    event: Event, application: PartnerApplication, players: list[Player]
) -> None:
    match = _record(event, players, application=application)
    OrganizerApplicationGrant.objects.filter(application=application).delete()

    assert not can_void_match(application, match)


def test_the_application_may_not_void_once_the_organizer_is_unverified(
    event: Event, application: PartnerApplication, players: list[Player]
) -> None:
    match = _record(event, players, application=application)
    verifier = event.organizer.verified_by
    assert verifier is not None
    unverify_organizer(event.organizer, actor=verifier)

    assert not can_void_match(application, match)


def test_an_unsaved_match_is_refused(application: PartnerApplication) -> None:
    unsaved: Match = MatchFactory.build()

    assert not can_void_match(application, unsaved)


def test_a_member_may_void(event: Event, players: list[Player]) -> None:
    match = _record(event, players, submitter=_member(event))

    assert can_void_match(_member(event), match)


def test_a_member_whose_player_plays_may_not_void(
    event: Event, players: list[Player]
) -> None:
    match = _record(event, players, submitter=_member(event))
    playing = _member(event, players[0].account)

    assert not can_void_match(playing, match)


def test_a_non_member_may_not_void(event: Event, players: list[Player]) -> None:
    match = _record(event, players, submitter=_member(event))
    outsider: User = UserFactory.create(mfa=True)

    assert not can_void_match(outsider, match)


def test_nobody_voids_a_self_reported_match(players: list[Player]) -> None:
    match = record_match(
        format=MatchFormat.SINGLES,
        team_a=players[:1],
        team_b=players[1:],
        games=((11, 7),),
        played_on=PLAYED_ON,
        submitted_by_user=players[0].account,
    ).match

    assert not can_void_match(players[0].account, match)
    assert not can_void_match(players[1].account, match)
