"""Review fix (issue #359): a stats rating mean comes with its reliability.

The OPEN standard requires any app that shows an OPEN rating to show its
reliability next to it. Each partner and opponent rating mean comes with
the plain mean of the same players' stored reliability, null exactly
when the rating mean is null, and the schema says why. Made-up data
only.
"""

from collections.abc import Iterator
from typing import Any

import pytest
from django.core.cache import cache
from django.test import Client

from apps.matches.models import RatingFormat, Team
from apps.players.tests.factories import PlayerFactory
from apps.ratings.tests.builders import saved_match
from apps.ratings.tests.factories import make_state

pytestmark = pytest.mark.django_db

RELIABILITY_NOTE = "requires any app that shows an OPEN rating to show its reliability"


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


def doubles(account: Any, code: str) -> dict[str, Any]:
    client = Client()
    client.force_login(account)
    body = client.get(f"/api/v1/players/{code}/stats").json()
    found: dict[str, Any] = body["stats"]["doubles"]
    return found


def test_each_rating_mean_comes_with_the_same_pairs_reliability() -> None:
    player = PlayerFactory.create()
    partner, first, second = (PlayerFactory.create() for _ in range(3))
    make_state(
        partner, rating_format=RatingFormat.DOUBLES, rating=3.0, reliability=40.0
    )
    make_state(first, rating_format=RatingFormat.DOUBLES, rating=4.0, reliability=50.0)
    make_state(second, rating_format=RatingFormat.DOUBLES, rating=5.0, reliability=70.0)
    saved_match(
        rating_format=RatingFormat.DOUBLES,
        players={Team.A: [player, partner], Team.B: [first, second]},
    )

    found = doubles(player.account, player.public_code)

    assert found["average_partner_reliability"] == pytest.approx(40.0)
    assert found["average_opponent_reliability"] == pytest.approx(60.0)


def test_the_reliability_mean_is_null_with_the_rating_mean() -> None:
    player = PlayerFactory.create()
    first = PlayerFactory.create()
    make_state(first, rating_format=RatingFormat.DOUBLES, rating=4.0, reliability=50.0)
    saved_match(
        rating_format=RatingFormat.DOUBLES,
        players={
            Team.A: [player, PlayerFactory.create()],
            Team.B: [first, PlayerFactory.create()],
        },
    )

    found = doubles(player.account, player.public_code)

    assert found["average_partner_rating"] is None
    assert found["average_partner_reliability"] is None
    assert found["average_opponent_reliability"] == pytest.approx(50.0)


def test_the_schema_says_why_the_reliability_is_there() -> None:
    document = Client().get("/api/v1/openapi.json").json()
    schema = document["components"]["schemas"]["FormatStatsOut"]["properties"]

    for name in ("average_partner_reliability", "average_opponent_reliability"):
        assert RELIABILITY_NOTE in " ".join(schema[name]["description"].split())
