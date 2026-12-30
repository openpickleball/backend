"""Exact rating gaps and equal team ratings are not split by float noise (#731).

Stored ratings have 3 decimals, so a gap of exactly 0.25 or 0.7 occurs, and
so do two doubles teams with the same mean. In floats, 4.1 - 3.85 is under
0.25, and the mean of 3.002 and 3.006 is under that of 3.0 and 3.008. Each
case goes from stored rows to the answer. Made-up data only.
"""

from collections.abc import Iterator, Sequence
from datetime import date, timedelta
from typing import Any

import pytest
from django.core.cache import cache
from django.test import Client

from apps.matches.models import Match, MatchFormat, RatingFormat, Team
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory
from apps.ratings.models import MatchUpdate
from apps.ratings.tests.builders import saved_match

pytestmark = pytest.mark.django_db

DAY = date(2026, 6, 1)


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    # The throttles' counters live in the cache.
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def me() -> Player:
    return PlayerFactory.create()


def won(
    me: Player, mine: Sequence[float], theirs: Sequence[float], on: date = DAY
) -> Match:
    """A match ``me`` won, with each player's stored rating before it."""
    doubles = len(mine) == 2
    own_team = [me, *(PlayerFactory.create() for _ in mine[1:])]
    other_team = [PlayerFactory.create() for _ in theirs]
    match, _ = saved_match(
        match_format=MatchFormat.DOUBLES if doubles else MatchFormat.SINGLES,
        players={Team.A: own_team, Team.B: other_team},
        played_on=on,
    )
    MatchUpdate(
        match=match,
        replay=None,
        rating_format=RatingFormat.DOUBLES if doubles else RatingFormat.SINGLES,
        expected_a=0.5,
        actual_a=0.5,
        win_probability_a=0.5,
        players={
            player.public_code: {
                "rating_before": rating,
                "rating_after": rating,
                "delta": 0.0,
                "reliability_after": 60.0,
            }
            for player, rating in zip(
                (*own_team, *other_team), (*mine, *theirs), strict=True
            )
        },
    ).save()
    return match


def ask(me: Player, match_format: str) -> dict[str, Any]:
    client = Client()
    client.force_login(me.account)
    response = client.get("/api/v1/me/insights/highlights", {"format": match_format})
    assert response.status_code == 200, response.content
    body: dict[str, Any] = response.json()
    return body


@pytest.mark.parametrize(
    ("mine", "theirs", "group"),
    [
        ([3.85], [4.1], "higher"),
        ([3.3], [3.55], "higher"),
        ([4.1], [3.85], "lower"),
        ([3.55], [3.3], "lower"),
        ([2.6], [3.3], "much_higher"),
        ([3.1], [3.8], "much_higher"),
        ([3.3], [2.6], "much_lower"),
        # A small real difference still counts.
        ([3.2], [3.449], "even"),
        ([3.0], [3.699], "higher"),
        # Doubles, by the means: 3.11 against 3.36, and 3.1 against 3.8.
        ([3.06, 3.16], [3.26, 3.46], "higher"),
        ([3.26, 3.46], [3.06, 3.16], "lower"),
        ([3.0, 3.2], [3.7, 3.9], "much_higher"),
        ([3.7, 3.9], [3.0, 3.2], "much_lower"),
    ],
)
def test_an_exact_gap_is_in_the_group_that_holds_it(
    me: Player, mine: list[float], theirs: list[float], group: str
) -> None:
    won(me, mine, theirs)

    body = ask(me, "doubles" if len(mine) == 2 else "singles")

    assert [gap["name"] for gap in body["rating_gaps"] if gap["matches_count"]] == [
        group
    ]


def test_wins_over_teams_with_equal_ratings_are_newest_first(me: Player) -> None:
    """Both teams' ratings are 3.004, from different pairs."""
    older = won(me, [3.0, 3.0], [3.0, 3.008])
    newer = won(me, [3.0, 3.0], [3.002, 3.006], on=DAY + timedelta(days=1))
    lower = won(me, [3.0, 3.0], [3.0, 3.007], on=DAY + timedelta(days=2))

    best = ask(me, "doubles")["best_wins"]["matches"]

    assert [match["code"] for match in best] == [
        newer.public_code,
        older.public_code,
        lower.public_code,
    ]
