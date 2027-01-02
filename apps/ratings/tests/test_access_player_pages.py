"""A player's page, and what partners read of it, hold only that player's
matches and ratings (#978).

Other players, who joined first, play the same formats and have ratings.
Every answer stays as it was before they played. Made-up data only.
"""

import secrets
from datetime import timedelta
from typing import Any

import pytest
from django.core.cache import cache
from django.test import Client
from django.utils import timezone
from oauth2_provider.models import get_access_token_model, set_token_value

from apps.accounts.tests.factories import UserFactory
from apps.matches.models import MatchFormat, RatingFormat, Team
from apps.partners.scopes import Scope
from apps.partners.tests.factories import approved_application
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory
from apps.ratings.tests.builders import saved_match
from apps.ratings.tests.factories import (
    make_history,
    make_match_update,
    make_replay,
    make_state,
)

pytestmark = pytest.mark.django_db

PLAYER = "/api/v1/players/{code}"
PARTNER = "/api/v1/partner/players/{code}"
PAGES = {
    "list_player_matches": PLAYER + "/matches",
    "get_player_ratings": PLAYER + "/ratings",
    "list_player_rating_history": PLAYER + "/rating-history",
    "get_player_peak_ratings": PLAYER + "/peak-ratings",
    "get_player_stats": PLAYER + "/stats",
    "get_player_head_to_head": PLAYER + "/stats/head-to-head/{opponent}",
    "list_player_partner_stats": PLAYER + "/stats/partners",
    "get_partner_player_ratings": PARTNER + "/ratings",
    "list_partner_player_rating_history": PARTNER + "/rating-history",
    "lookup_partner_ratings": "/api/v1/partner/ratings?player={code}&include_peaks=true",
}


@pytest.fixture
def strangers() -> list[Player]:
    return [PlayerFactory.create() for _ in range(4)]


@pytest.fixture
def four(strangers: list[Player]) -> list[Player]:
    """The player whose page is read, a partner, and two opponents."""
    return [PlayerFactory.create() for _ in range(4)]


def _play(team: list[Player], *, rating: float) -> None:
    """One doubles match the first two win, with a rating of each player."""
    day = timezone.now().date() - timedelta(days=30)
    match, _ = saved_match(
        match_format=MatchFormat.DOUBLES,
        players={Team.A: team[:2], Team.B: team[2:]},
        games=((11, 5), (11, 7)),
        played_on=day,
    )
    make_match_update(
        match,
        make_replay(),
        dict.fromkeys(team, (rating, 80.0)),
        rating_format=RatingFormat.DOUBLES,
    )
    for player in team:
        values = {"rating_format": RatingFormat.DOUBLES, "rating": rating}
        make_state(player, **values)
        make_history(player, **values)


def _partner_token() -> dict[str, str]:
    raw = secrets.token_urlsafe(32)
    token = get_access_token_model()(
        application=approved_application(),
        scope=Scope.RATINGS_READ,
        expires=timezone.now() + timedelta(hours=1),
    )
    set_token_value(token, raw)
    token.save()
    return {"Authorization": f"Bearer {raw}"}


def _read(operation_id: str, four: list[Player], viewer: Any) -> dict[str, Any]:
    cache.clear()
    client, headers = Client(), {}
    if "partner_" in operation_id and "stats" not in operation_id:
        headers = _partner_token()
    else:
        client.force_login(viewer)
    path = PAGES[operation_id].format(
        code=four[0].public_code, opponent=four[2].public_code
    )
    response = client.get(path, headers=headers)
    assert response.status_code == 200, response.content
    body: dict[str, Any] = response.json()
    return body


@pytest.mark.parametrize("own", [True, False], ids=["own", "another viewer"])
@pytest.mark.parametrize("operation_id", sorted(PAGES))
def test_other_players_matches_and_ratings_change_nothing(
    operation_id: str, own: bool, strangers: list[Player], four: list[Player]
) -> None:
    viewer = four[0].account if own else UserFactory.create()
    _play(four, rating=3.5)
    before = _read(operation_id, four, viewer)

    _play(strangers, rating=5.0)

    assert _read(operation_id, four, viewer) == before
    # Theirs is an answer of its own, so there was something to leave out.
    assert _read(operation_id, strangers, viewer) != before
