"""A late hold notice speaks only for the holds of its own change (#712).

A team that vouched on the first hold owes nothing for it, and the second
hold has its own notice, so the first one does not tell the team of it.
Made-up data only.
"""

from collections import Counter
from collections.abc import Callable
from typing import Any

import pytest

from apps.matches.tests.repeat_builders import (
    S1,
    S2,
    S3,
    confirm_report,
    direct_sender,
    four_players,
    hold_notices,
    report,
)
from apps.matches.workflow import vouch_for_match

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("late", ["first", "second"])
def test_a_second_hold_is_told_once_to_a_team_that_vouched_on_the_first(
    late: str, django_capture_on_commit_callbacks: Callable[..., Any]
) -> None:
    players = four_players()
    reported = report(players, S1)
    trusted = direct_sender().send(players, S2)
    vouch_for_match(trusted, actor=players[0].account)
    with django_capture_on_commit_callbacks(execute=False) as first:
        confirm_report(reported, players)
    with django_capture_on_commit_callbacks(execute=False) as second:
        direct_sender().send(players, S3)

    order = [*second, *first] if late == "first" else [*first, *second]
    with django_capture_on_commit_callbacks(execute=True):
        for callback in order:
            callback()

    assert hold_notices(trusted) == Counter(player.account_id for player in players)
