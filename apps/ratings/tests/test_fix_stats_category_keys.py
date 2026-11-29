"""Review fix (issue #359): another Account gets no category stats keys.

A count under ``mixed_doubles``, ``doubles_men``, or ``doubles_women``,
next to a match history that lists the players, reveals co-players'
gender divisions (ADR 0024), and a player's own. Another Account gets
only ``singles`` and ``doubles``. The player gets every key. Made-up data
only.
"""

from collections.abc import Iterator
from typing import Any

import pytest
from django.core.cache import cache
from django.test import Client

from apps.accounts.tests.factories import UserFactory
from apps.matches.models import MatchFormat, RatingFormat, Team
from apps.players.models import Player, Visibility
from apps.players.services import update_privacy
from apps.players.tests.factories import PlayerFactory
from apps.ratings.tests.builders import saved_match

pytestmark = pytest.mark.django_db

CATEGORIES = [
    RatingFormat.MIXED_DOUBLES,
    RatingFormat.DOUBLES_MEN,
    RatingFormat.DOUBLES_WOMEN,
]


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


def keys(account: Any, code: str) -> set[str]:
    client = Client()
    client.force_login(account)
    return set(client.get(f"/api/v1/players/{code}/stats").json()["stats"])


def play(player: Player, rating_format: str) -> None:
    saved_match(
        rating_format=rating_format,
        players={
            Team.A: [player, PlayerFactory.create()],
            Team.B: [PlayerFactory.create(), PlayerFactory.create()],
        },
    )
    saved_match(
        match_format=MatchFormat.SINGLES,
        players={Team.A: [player], Team.B: [PlayerFactory.create()]},
    )


@pytest.mark.parametrize("category", CATEGORIES)
def test_another_account_gets_only_singles_and_doubles(category: str) -> None:
    player = PlayerFactory.create()
    play(player, category)

    assert keys(UserFactory.create(), player.public_code) == {"singles", "doubles"}
    assert keys(player.account, player.public_code) == {
        "singles",
        "doubles",
        category,
    }


def test_a_minor_who_shows_stats_shows_no_category() -> None:
    minor = PlayerFactory.create(minor=True)
    update_privacy(
        player=minor,
        actor=minor.account,
        changes={
            "stats_visibility": Visibility.SIGNED_IN,
            "match_history_visibility": Visibility.SIGNED_IN,
        },
    )
    play(minor, RatingFormat.DOUBLES_WOMEN)

    assert keys(UserFactory.create(), minor.public_code) == {"singles", "doubles"}
