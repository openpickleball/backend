"""Review fix (issue #359): no match code next to an opponent's hidden rating.

A live update's stored delta and values, the match's scores, and the
public engine config let a viewer solve for the opponent's rating at
match time. So another Account sees a singles code only when it may see
every other player's current rating there: its own Player, or an active
Account (every signed-in Account sees current ratings, ADR 0097). The
player still sees every code. Made-up data only.
"""

from collections.abc import Iterator
from typing import Any

import pytest
from django.core.cache import cache
from django.test import Client

from apps.accounts.tests.factories import UserFactory
from apps.matches.models import Match, MatchFormat, RatingFormat, Team
from apps.players.models import Player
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


def beat(player: Player, opponent: Player) -> Match:
    match, _ = saved_match(
        match_format=MatchFormat.SINGLES,
        players={Team.A: [player], Team.B: [opponent]},
        games=((11, 4),),
    )
    make_history(
        player,
        kind=RatingChangeKind.LIVE_UPDATE,
        match=match,
        rating_format=RatingFormat.SINGLES,
        delta=0.05,
    )
    return match


def deactivate(player: Player) -> None:
    account = player.account
    account.is_active = False
    account.save(update_fields=["is_active"])


def test_the_code_shows_against_a_minor() -> None:
    # A minor's current ratings are shown to signed-in Accounts (ADR 0097).
    player = PlayerFactory.create()
    minor = PlayerFactory.create(minor=True)
    match = beat(player, minor)

    assert code_seen(UserFactory.create(), player) == match.public_code
    assert code_seen(player.account, player) == match.public_code


def test_no_code_when_the_opponents_account_is_inactive() -> None:
    player = PlayerFactory.create()
    opponent = PlayerFactory.create()
    match = beat(player, opponent)
    deactivate(opponent)

    assert code_seen(UserFactory.create(), player) is None
    assert code_seen(player.account, player) == match.public_code


def test_the_code_shows_when_the_opponents_rating_is_shown() -> None:
    player = PlayerFactory.create()
    match = beat(player, PlayerFactory.create())

    assert code_seen(UserFactory.create(), player) == match.public_code


def test_the_opponent_sees_the_code_of_their_own_match() -> None:
    player = PlayerFactory.create()
    minor = PlayerFactory.create(minor=True)
    match = beat(player, minor)

    assert code_seen(minor.account, player) == match.public_code
