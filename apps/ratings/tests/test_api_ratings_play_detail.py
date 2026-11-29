"""Matches played and last played on each rating (issue #405).

Each rating in the lookup carries the stored ``matches_played`` and
``last_played``, the values the data export gives. The player always sees
them. Another Account sees them only on the ``singles`` and ``doubles``
ratings: on a doubles category (mixed, men's, women's) they are null,
since a count or a date there could be tied to the player's matches and
name each match's category, so the other players' gender divisions (ADR
0024, ADR 0073). The lookup takes a fixed number of queries. Made-up data
only.
"""

from collections.abc import Iterator
from datetime import date
from typing import Any

import pytest
from django.core.cache import cache
from django.test import Client
from pytest_django import DjangoAssertNumQueries

from apps.accounts.tests.factories import UserFactory
from apps.matches.models import RatingFormat
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory
from apps.ratings.tests.factories import make_state

pytestmark = pytest.mark.django_db

CATEGORIES = (
    RatingFormat.MIXED_DOUBLES,
    RatingFormat.DOUBLES_MEN,
    RatingFormat.DOUBLES_WOMEN,
)
# Signing in takes three (the session, the Account, and the session
# lifetime check), then the Player with its Account and privacy, then the
# ratings.
LOOKUP_QUERIES = 5


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


def signed_in(account: Any) -> Client:
    client = Client()
    client.force_login(account)
    return client


def ratings(client: Client, player: Player) -> dict[str, Any]:
    response = client.get(f"/api/v1/players/{player.public_code}/ratings")
    assert response.status_code == 200
    body: dict[str, Any] = response.json()["ratings"]
    return body


@pytest.fixture
def player() -> Player:
    """A player rated in every format, each with its own count and date."""
    subject = PlayerFactory.create()
    for day, rating_format in enumerate(RatingFormat.values, start=1):
        make_state(
            subject,
            rating_format=rating_format,
            matches_played=10 + day,
            last_played=date(2026, 3, day),
        )
    return subject


def expected(rating_format: str) -> tuple[int, str]:
    day = RatingFormat.values.index(rating_format) + 1
    return 10 + day, date(2026, 3, day).isoformat()


def test_the_player_sees_both_on_every_format(player: Player) -> None:
    body = ratings(signed_in(player.account), player)

    assert set(body) == set(RatingFormat.values)
    for rating_format, entry in body.items():
        assert (entry["matches_played"], entry["last_played"]) == expected(
            rating_format
        )


@pytest.mark.parametrize("rating_format", [RatingFormat.SINGLES, RatingFormat.DOUBLES])
def test_another_account_sees_both_on_singles_and_doubles(
    player: Player, rating_format: RatingFormat
) -> None:
    entry = ratings(signed_in(UserFactory.create()), player)[rating_format]

    assert (entry["matches_played"], entry["last_played"]) == expected(rating_format)


@pytest.mark.parametrize("rating_format", CATEGORIES)
def test_another_account_gets_null_on_a_category(
    player: Player, rating_format: RatingFormat
) -> None:
    entry = ratings(signed_in(UserFactory.create()), player)[rating_format]

    assert entry["matches_played"] is None
    assert entry["last_played"] is None
    # The rating itself is still shown, with its reliability.
    assert entry["rating"] is not None
    assert entry["reliability"] is not None


def test_another_players_own_account_is_not_the_player(player: Player) -> None:
    # Another player, signed in with their own Player, is still another
    # Account.
    other = PlayerFactory.create()

    body = ratings(signed_in(other.account), player)

    for rating_format in CATEGORIES:
        assert body[rating_format]["matches_played"] is None


def test_no_match_yet_gives_zero_and_null() -> None:
    fresh = PlayerFactory.create()
    make_state(
        fresh,
        rating_format=RatingFormat.SINGLES,
        matches_played=0,
        last_played=None,
    )

    entry = ratings(signed_in(UserFactory.create()), fresh)["singles"]

    assert entry["matches_played"] == 0
    assert entry["last_played"] is None


@pytest.mark.parametrize("own", [True, False])
def test_the_lookup_takes_a_fixed_number_of_queries(
    player: Player, own: bool, django_assert_num_queries: DjangoAssertNumQueries
) -> None:
    client = signed_in(player.account if own else UserFactory.create())

    with django_assert_num_queries(LOOKUP_QUERIES):
        ratings(client, player)
