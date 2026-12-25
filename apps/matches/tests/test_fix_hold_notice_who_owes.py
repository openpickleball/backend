"""A hold notice goes to each side that owes a vouch, once (#712).

The end of a hold can move after it began, so it does not say which hold
came first. And a side may have vouched before a report's confirmation
made the flag ask it. Made-up data only.
"""

from collections import Counter
from collections.abc import Callable
from typing import Any

import pytest

from apps.matches.models import Match
from apps.matches.tests.repeat_builders import (
    S1,
    S2,
    S3,
    an_event,
    confirm_report,
    direct_sender,
    event_sender,
    four_players,
    hold_notices,
    member_of,
    report,
)
from apps.matches.workflow import vouch_for_match
from apps.players.models import Player

pytestmark = pytest.mark.django_db

Capture = Callable[..., Any]


def _accounts(players: list[Player]) -> Counter[int]:
    return Counter(player.account_id for player in players)


def test_a_hold_whose_period_moves_still_tells_the_match_once(
    django_capture_on_commit_callbacks: Capture,
) -> None:
    players = four_players()
    held = direct_sender().send(players, S2)
    reported = report(players, S1)
    with django_capture_on_commit_callbacks(execute=False) as waiting:
        direct_sender().send(players, S1)
    with django_capture_on_commit_callbacks(execute=True):
        direct_sender().send(players, S3)
    with django_capture_on_commit_callbacks(execute=True):
        confirm_report(reported, players)
    with django_capture_on_commit_callbacks(execute=True):
        for callback in waiting:
            callback()

    assert not held.is_counted()
    assert hold_notices(held) == _accounts(players)


def _confirm_after_vouch(match: Match, reported: Match, players: list[Player]) -> None:
    confirm_report(reported, players)
    assert not match.is_counted()


def test_a_team_that_vouched_before_the_confirmation_is_not_told(
    django_capture_on_commit_callbacks: Capture,
) -> None:
    players = four_players()
    reported = report(players, S1)
    trusted = direct_sender().send(players, S2)
    vouch_for_match(trusted, actor=players[0].account)

    with django_capture_on_commit_callbacks(execute=True):
        _confirm_after_vouch(trusted, reported, players)

    assert hold_notices(trusted) == _accounts(players[2:])
    assert hold_notices(reported) == _accounts(players)


def test_an_organizer_that_vouched_before_the_confirmation_is_not_told(
    django_capture_on_commit_callbacks: Capture,
) -> None:
    players = four_players()
    event = an_event()
    member = member_of(event)
    reported = report(players, S1)
    trusted = event_sender(event).send(players, S2)
    vouch_for_match(trusted, actor=member)

    with django_capture_on_commit_callbacks(execute=True):
        _confirm_after_vouch(trusted, reported, players)

    assert not hold_notices(trusted)
    assert hold_notices(reported) == _accounts(players)


def test_an_app_that_vouched_before_the_confirmation_covers_both_teams(
    django_capture_on_commit_callbacks: Capture,
) -> None:
    players = four_players()
    app = direct_sender()
    reported = report(players, S1)
    trusted = app.send(players, S2)
    vouch_for_match(trusted, actor=app.application)

    with django_capture_on_commit_callbacks(execute=True):
        _confirm_after_vouch(trusted, reported, players)

    assert not hold_notices(trusted)
    assert hold_notices(reported) == _accounts(players)
