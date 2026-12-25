"""Review fix (issue #359): the match code and the opponent's history.

A live update's delta and values, the match's scores, and the public
engine config let a viewer solve for the opponent's rating at the match
date, which is part of the opponent's rating history. Since ADR 0097
every signed-in Account sees every rating history while the player's
Account is active, so the deprecated ``rating_history_visibility``
column hides no code. The opponent sees the code of their own match,
and the player sees every code. Made-up data only.
"""

from collections.abc import Iterator
from typing import Any

import pytest
from django.core.cache import cache
from django.test import Client

from apps.accounts.tests.factories import UserFactory
from apps.matches.models import Match, MatchFormat, RatingFormat, Team
from apps.players.models import Player, PlayerPrivacy, Visibility
from apps.players.tests.factories import PlayerFactory
from apps.ratings.models import RatingChangeKind
from apps.ratings.tests.builders import saved_match
from apps.ratings.tests.factories import make_history

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


def code_seen(account: Any, player: Player) -> str | None:
    client = Client()
    client.force_login(account)
    body = client.get(f"/api/v1/players/{player.public_code}/rating-history").json()
    (item,) = body["items"]
    found: str | None = item["match"]
    return found


@pytest.fixture
def opponent() -> Player:
    """An adult whose deprecated rating history column is private."""
    hidden = PlayerFactory.create()
    PlayerPrivacy.objects.filter(player=hidden).update(
        rating_history_visibility=Visibility.PRIVATE
    )
    return hidden


@pytest.fixture
def player() -> Player:
    return PlayerFactory.create()


@pytest.fixture
def match(player: Player, opponent: Player) -> Match:
    played, _ = saved_match(
        match_format=MatchFormat.SINGLES,
        players={Team.A: [player], Team.B: [opponent]},
        games=((11, 4),),
    )
    make_history(
        player,
        kind=RatingChangeKind.LIVE_UPDATE,
        match=played,
        rating_format=RatingFormat.SINGLES,
        delta=0.05,
    )
    return played


def test_another_account_sees_the_code(player: Player, match: Match) -> None:
    assert code_seen(UserFactory.create(), player) == match.public_code


def test_the_opponent_sees_the_code_of_their_own_match(
    player: Player, opponent: Player, match: Match
) -> None:
    assert code_seen(opponent.account, player) == match.public_code


def test_the_player_sees_the_code(player: Player, match: Match) -> None:
    assert code_seen(player.account, player) == match.public_code
