"""The smallest population that has rating percentiles (#729, ADR 0109).

A format with fewer than 20 players in its population stores no
percentile, and a refresh removes values an earlier, smaller minimum
allowed. These tests run against the real minimum; the arithmetic and who
counts are in ``test_percentiles.py``. Made-up data only.
"""

from collections.abc import Callable, Iterator
from datetime import date
from typing import Any

import pytest
from django.core.cache import cache
from django.test import Client
from django.utils import timezone

from apps.accounts.tests.factories import UserFactory
from apps.matches.models import RatingFormat
from apps.players.models import Player
from apps.players.services import update_privacy
from apps.players.tests.factories import PlayerFactory
from apps.ratings.models import RatingPercentile
from apps.ratings.percentiles import (
    PERCENTILE_MINIMUM_POPULATION,
    refresh_percentiles,
)
from apps.ratings.tests.factories import make_state

pytestmark = pytest.mark.django_db

CaptureOnCommit = Callable[..., Any]


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


def rated(count: int, rating_format: str = RatingFormat.SINGLES) -> list[Player]:
    """``count`` adults in rankings, rated 0, 1, 2, and so on."""
    players: list[Player] = [PlayerFactory.create() for _ in range(count)]
    for value, player in enumerate(players):
        make_state(
            player,
            rating_format=rating_format,
            rating=float(value),
            established=True,
            calculated_as_of=date(2026, 3, 31),
        )
    return players


def store(players: list[Player], rating_format: str = RatingFormat.SINGLES) -> None:
    """Rows as a refresh under a smaller minimum left them."""
    RatingPercentile.objects.bulk_create(
        RatingPercentile(
            player=player,
            rating_format=rating_format,
            percentile=50,
            refreshed_at=timezone.now(),
        )
        for player in players
    )


def shown(client: Client, player: Player) -> int | None:
    response = client.get(f"/api/v1/players/{player.public_code}/ratings")
    assert response.status_code == 200, response.json()
    value: int | None = response.json()["ratings"]["singles"]["percentile"]
    return value


def test_the_minimum_population_is_twenty() -> None:
    assert PERCENTILE_MINIMUM_POPULATION == 20


def test_nineteen_players_store_nothing() -> None:
    rated(19)

    outcome = refresh_percentiles()

    assert RatingPercentile.objects.count() == 0
    assert outcome.stored == 0


def test_twenty_players_store_a_value_each() -> None:
    players = rated(20)

    outcome = refresh_percentiles()

    assert outcome.stored == 20
    values = dict(RatingPercentile.objects.values_list("player_id", "percentile"))
    assert [values[player.pk] for player in players] == [
        lower * 100 // 19 for lower in range(20)
    ]


def test_a_format_that_falls_from_twenty_to_nineteen_loses_every_value() -> None:
    players = rated(20)
    refresh_percentiles()
    update_privacy(
        player=players[0],
        actor=players[0].account,
        changes={"ranking_visibility": "private"},
    )

    outcome = refresh_percentiles()

    assert RatingPercentile.objects.count() == 0
    assert outcome.removed == 20


def test_a_refresh_removes_values_stored_under_the_old_minimum() -> None:
    store(rated(19))
    doubles = rated(20, RatingFormat.DOUBLES)

    outcome = refresh_percentiles()

    assert outcome.removed == 19
    # The format that has enough players keeps its values.
    assert set(RatingPercentile.objects.values_list("player_id", "rating_format")) == {
        (player.pk, "doubles") for player in doubles
    }


def test_the_lookup_is_null_with_nineteen_players_and_not_with_twenty(
    django_capture_on_commit_callbacks: CaptureOnCommit,
) -> None:
    players = rated(19)
    store(players)
    client = Client()
    client.force_login(UserFactory.create())

    with django_capture_on_commit_callbacks(execute=True):
        refresh_percentiles()
    assert [shown(client, player) for player in players] == [None] * 19

    # Rated 0, as the lowest of the others is.
    [newcomer] = rated(1)
    with django_capture_on_commit_callbacks(execute=True):
        refresh_percentiles()
    assert shown(client, newcomer) == 0
    assert shown(client, players[-1]) == 100
