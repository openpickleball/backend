"""Review fix (issue #359): no match code next to an opponent's hidden history.

An adult's current ratings are always shown, but the adult can hide
their rating history. A live update's delta and values, the match's
scores, and the public engine config let a viewer solve for the
opponent's rating at the match date, which is part of that history. So
another Account sees a singles code only while the opponent's rating
history is shown to it too. The opponent sees the code of their own
match, and the player sees every code. Made-up data only.
"""

from collections.abc import Iterator
from typing import Any

import pytest
from django.core.cache import cache
from django.test import Client

from apps.accounts.tests.factories import UserFactory
from apps.matches.models import Match, MatchFormat, RatingFormat, Team
from apps.players.models import Player, Visibility
from apps.players.services import update_privacy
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
    """An adult whose rating history is private."""
    hidden = PlayerFactory.create()
    update_privacy(
        player=hidden,
        actor=hidden.account,
        changes={"rating_history_visibility": Visibility.PRIVATE},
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


def test_another_account_gets_no_code(player: Player, match: Match) -> None:
    assert code_seen(UserFactory.create(), player) is None


def test_the_opponent_sees_the_code_of_their_own_match(
    player: Player, opponent: Player, match: Match
) -> None:
    assert code_seen(opponent.account, player) == match.public_code


def test_the_player_sees_the_code(player: Player, match: Match) -> None:
    assert code_seen(player.account, player) == match.public_code
