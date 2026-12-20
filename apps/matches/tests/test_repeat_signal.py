"""The ``same_scores`` signal: one sender sent the same scores twice for
the same teams and day (#712, ADR 0148). It holds nothing. Made-up data
only."""

import pytest

from apps.events.models import Event
from apps.matches.models import FlagRule, Match, MatchFlag, MatchStatus
from apps.matches.tests.factories import void_for_test
from apps.matches.tests.repeat_builders import (
    S1,
    S2,
    ResultsSheet,
    an_event,
    counted,
    direct_sender,
    event_sender,
    four_players,
    member_of,
    report,
)
from apps.players.models import Player

pytestmark = pytest.mark.django_db


@pytest.fixture
def players() -> list[Player]:
    return four_players()


@pytest.fixture
def event() -> Event:
    return an_event()


def _flagged() -> list[Match]:
    return [
        flag.match
        for flag in MatchFlag.objects.filter(rule=FlagRule.SAME_SCORES).order_by("pk")
    ]


@pytest.mark.parametrize("direct", [True, False], ids=["direct", "event"])
def test_an_apps_second_match_with_the_same_scores(
    direct: bool, event: Event, players: list[Player]
) -> None:
    app = direct_sender() if direct else event_sender(event)
    app.send(players, S1)
    app.send(players, S2)
    assert _flagged() == []

    again = app.send(players, S1)

    assert _flagged() == [again]
    assert counted() == 3


def test_two_members_files_are_one_sender(event: Event, players: list[Player]) -> None:
    ResultsSheet(event, member_of(event), ((S1, 1),)).send_all(players)

    sheet = ResultsSheet(event, member_of(event), ((S1, 1), (S1, 2)))
    _refused, second = sheet.send_all(players)

    assert _flagged() == [second]


def test_other_senders_and_voided_matches_never_flag(
    event: Event, players: list[Player]
) -> None:
    report(players, S1)
    app = direct_sender()
    first = app.send(players, S1)
    assert _flagged() == []

    void_for_test(first, actor=app.application)
    assert app.send(players, S1).status == MatchStatus.CONFIRMED

    assert _flagged() == []
