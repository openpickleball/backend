"""The match map gives no rating of the player's own (#786).

A match with a player whose rating is hidden is left out. The player's own
ratings in the matches around it would still give back what it changed, and
with the scores an estimate of the hidden rating. Made-up data only.
"""

from collections.abc import Iterator
from datetime import date, timedelta
from typing import Any

import pytest
from django.core.cache import cache
from django.test import Client

from apps.matches.models import MatchFormat, RatingFormat, Team
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory
from apps.ratings.models import MatchUpdate
from apps.ratings.tests.builders import saved_match
from apps.ratings.tests.factories import make_replay

pytestmark = pytest.mark.django_db

PATH = "/api/v1/me/insights/match-map"
FIRST_DAY = date(2026, 5, 20)
KEYS = {
    "code",
    "played_on",
    "result",
    "opponent_rating",
    "opponent_reliability",
    "provisional",
}


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    # The throttles' counters live in the cache.
    cache.clear()
    yield
    cache.clear()


def numbers(value: Any) -> set[float]:
    """Every number anywhere in a JSON value."""
    if isinstance(value, dict):
        return set().union(*(numbers(item) for item in value.values()))
    if isinstance(value, list):
        return set().union(*(numbers(item) for item in value))
    if isinstance(value, int | float) and not isinstance(value, bool):
        return {float(value)}
    return set()


def test_the_players_own_ratings_around_a_left_out_match_are_not_given() -> None:
    """A on day 20, the hidden player on day 21, then five others."""
    me: Player = PlayerFactory.create()
    opponents: list[Player] = [PlayerFactory.create() for _ in range(7)]
    replay = make_replay()
    own: set[float] = set()
    codes = []
    for number, opponent in enumerate(opponents):
        match, _ = saved_match(
            match_format=MatchFormat.SINGLES,
            players={Team.A: [me], Team.B: [opponent]},
            games=((11, 5), (11, 7)),
            played_on=FIRST_DAY + timedelta(days=number),
        )
        before = round(3.511 + 0.017 * number, 3)
        mine = {
            "rating_before": before,
            "rating_after": round(before + 0.017, 3),
            "delta": 0.017,
            "reliability_after": 41.3 + number,
        }
        own |= set(mine.values())
        MatchUpdate(
            match=match,
            replay=replay,
            rating_format=RatingFormat.SINGLES,
            expected_a=0.5,
            actual_a=0.6,
            win_probability_a=0.5,
            players={
                me.public_code: mine,
                opponent.public_code: {
                    "rating_before": 4.25,
                    "rating_after": 4.233,
                    "delta": -0.017,
                    "reliability_after": 60.0,
                },
            },
        ).save()
        codes.append(match.public_code)
    hidden = opponents[1].account
    hidden.is_active = False
    hidden.save(update_fields=["is_active"])
    client = Client()
    client.force_login(me.account)

    response = client.get(PATH, {"format": "singles"})

    assert response.status_code == 200
    body = response.json()
    assert body["matches_left_out"] == 1
    assert [match["code"] for match in body["matches"]] == [codes[0], *codes[2:]]
    assert [set(match) for match in body["matches"]] == [KEYS] * 6
    assert numbers(body) & own == set()
