"""Review fix (issue #359): the means need the match history.

With one partner, the partner mean is that partner's exact rating, which
identifies the partner. So another Account gets partner and opponent
means only while it may see the player's match history, which names the
partners anyway. Since ADR 0097 every signed-in Account sees the match
history while the player's Account is active, so the deprecated
``match_history_visibility`` column hides no mean. The player always
gets them. Made-up data only.
"""

from collections.abc import Iterator
from typing import Any

import pytest
from django.core.cache import cache
from django.test import Client

from apps.accounts.tests.factories import UserFactory
from apps.matches.models import RatingFormat, Team
from apps.players.models import Player, PlayerPrivacy, Visibility
from apps.players.tests.factories import PlayerFactory
from apps.ratings.tests.builders import saved_match
from apps.ratings.tests.factories import make_state

pytestmark = pytest.mark.django_db

MEANS = ("average_partner_rating", "average_opponent_rating")


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


def doubles(account: Any, code: str) -> dict[str, Any]:
    client = Client()
    client.force_login(account)
    found: dict[str, Any] = client.get(f"/api/v1/players/{code}/stats").json()["stats"][
        "doubles"
    ]
    return found


@pytest.fixture
def player() -> Player:
    """A player with one counted doubles match, every other player rated."""
    subject = PlayerFactory.create()
    others = [PlayerFactory.create() for _ in range(3)]
    for other, rating in zip(others, (3.25, 4.0, 4.5), strict=True):
        make_state(other, rating_format=RatingFormat.DOUBLES, rating=rating)
    saved_match(
        rating_format=RatingFormat.DOUBLES,
        players={Team.A: [subject, others[0]], Team.B: others[1:]},
    )
    return subject


def test_the_deprecated_column_hides_no_means(player: Player) -> None:
    PlayerPrivacy.objects.filter(player=player).update(
        match_history_visibility=Visibility.PRIVATE
    )

    other = doubles(UserFactory.create(), player.public_code)
    own = doubles(player.account, player.public_code)

    assert other["matches_played"] == 1
    for mean in MEANS:
        assert other[mean] == own[mean]
    assert own["average_partner_rating"] == pytest.approx(3.25)
    assert own["average_opponent_rating"] == pytest.approx(4.25)


def test_another_account_gets_the_means_while_match_history_is_shown(
    player: Player,
) -> None:
    other = doubles(UserFactory.create(), player.public_code)

    assert other["average_partner_rating"] == pytest.approx(3.25)
    assert other["average_opponent_rating"] == pytest.approx(4.25)
