"""Players vouch for a held trial match that also names a Club (#371).

A trial match has a player vouch level whether or not it names a Club:
the club-only rule (no vouch level) is for a legacy match with a Club and
no Event. Every vouch helper must agree. Made-up data only.
"""

from datetime import date

import pytest

from apps.accounts.tests.factories import UserFactory
from apps.clubs.tests.factories import (
    ClubFactory,
    ClubOrganizerGrantFactory,
    OrganizerMemberFactory,
    verified_organizer,
)
from apps.events.tests.factories import EventFactory
from apps.matches.models import FlagReason, Match, MatchFlag, MatchFormat
from apps.matches.notices import _side_vouched
from apps.matches.permissions import VouchLevel, vouch_level
from apps.matches.services import record_match
from apps.matches.workflow import (
    vouch_for_match,
    vouchable_holds,
    vouched_at_own_level,
)
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db


def test_players_resolve_the_hold_on_a_trial_match_with_a_club() -> None:
    organizer = verified_organizer(trial=True)
    club = ClubFactory.create()
    ClubOrganizerGrantFactory.create(club=club, organizer=organizer)
    event = EventFactory.create(organizer=organizer)
    member = UserFactory.create()
    OrganizerMemberFactory.create(organizer=organizer, account=member)
    players = [PlayerFactory.create() for _ in range(4)]

    def record(games: tuple[tuple[int, int], ...]) -> Match:
        return record_match(
            format=MatchFormat.DOUBLES,
            team_a=players[:2],
            team_b=players[2:],
            games=games,
            played_on=date(2026, 4, 2),
            submitted_by_user=member,
            event=event,
            club=club,
        ).match

    first = record(((11, 7), (11, 8)))
    second = record(((11, 3), (11, 4)))
    flag = MatchFlag.objects.get(reason=FlagReason.POSSIBLE_DUPLICATE)
    for match in (first, second):
        assert vouch_level(players[0].account, match) == VouchLevel.PLAYER
        assert match in vouchable_holds(players[0].account)
        vouch_for_match(match, actor=players[0].account)
        assert vouched_at_own_level(match, players[0].account)
        assert _side_vouched(flag, match, "A")
        vouch_for_match(match, actor=players[3].account)
    flag.refresh_from_db()
    assert flag.resolved_at is not None
