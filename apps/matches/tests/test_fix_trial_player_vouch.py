"""Players vouch for a trial match's holds, as for a self-reported match.

The Organizer cannot vouch on its trial matches (#371), so without a
player level a held trial match could never be vouched for: a real
rematch would be voided by the hold period, and the trial could never
end. Made-up data only.
"""

from collections.abc import Callable
from datetime import date
from typing import Any

import pytest
from django.core import mail

from apps.accounts.tests.factories import UserFactory
from apps.clubs.tests.factories import OrganizerMemberFactory, verified_organizer
from apps.events.tests.factories import EventFactory
from apps.matches.models import FlagReason, Match, MatchFlag, MatchFormat
from apps.matches.permissions import VouchLevel, vouch_level
from apps.matches.services import record_match
from apps.matches.workflow import (
    confirm_match,
    vouch_for_match,
    vouchable_holds,
    vouched_at_own_level,
)
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

Capture = Callable[..., Any]
HOLD = "is on hold on OPEN"


def _rematch(capture: Capture) -> tuple[Any, list[Any], Match, Match]:
    organizer = verified_organizer(trial=True)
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
            played_on=date(2026, 4, 1),
            submitted_by_user=member,
            event=event,
        ).match

    first = record(((11, 7), (11, 8)))
    mail.outbox.clear()
    with capture(execute=True):
        second = record(((11, 3), (11, 4)))
    return member, players, first, second


def test_players_vouch_for_a_held_trial_rematch(
    django_capture_on_commit_callbacks: Capture,
) -> None:
    member, players, first, second = _rematch(django_capture_on_commit_callbacks)
    for match in (first, second):
        confirm_match(match, actor=players[0].account)
        confirm_match(match, actor=players[2].account)
    assert vouch_level(players[0].account, first) == VouchLevel.PLAYER
    assert vouch_level(member, first) is None
    assert set(vouchable_holds(players[0].account)) == {first, second}
    for match in (first, second):
        vouch_for_match(match, actor=players[0].account)
        assert vouched_at_own_level(match, players[0].account)
        vouch_for_match(match, actor=players[3].account)
    flag = MatchFlag.objects.get(reason=FlagReason.POSSIBLE_DUPLICATE)
    assert flag.resolved_at is not None
    assert set(Match.objects.counted()) == {first, second}


def test_one_team_alone_does_not_resolve_the_hold(
    django_capture_on_commit_callbacks: Capture,
) -> None:
    _member, players, first, second = _rematch(django_capture_on_commit_callbacks)
    for match in (first, second):
        vouch_for_match(match, actor=players[0].account)
    flag = MatchFlag.objects.get(reason=FlagReason.POSSIBLE_DUPLICATE)
    assert flag.resolved_at is None


def test_the_hold_notice_goes_to_the_trial_matchs_players(
    django_capture_on_commit_callbacks: Capture,
) -> None:
    member, players, _first, _second = _rematch(django_capture_on_commit_callbacks)
    # The hold arrives in the digest with the confirmation request (#37).
    told = {
        message.to[0]
        for message in mail.outbox
        if HOLD in str(message.subject) or "MATCHES ON HOLD" in str(message.body)
    }
    assert {p.account.email for p in players} <= told
    assert member.email not in told
