"""Review fix (issue #359): exact query counts for the history and stats.

A rating history page and the stats take a fixed number of queries,
however many matches they cover, for the player and for another Account.
The counts include signing in. Made-up data only.
"""

from collections.abc import Iterator
from typing import Any

import pytest
from django.core.cache import cache
from django.test import Client
from pytest_django import DjangoAssertNumQueries

from apps.accounts.tests.factories import UserFactory
from apps.matches.models import MatchFormat, RatingFormat, Team
from apps.players.models import Player, Visibility
from apps.players.services import update_privacy
from apps.players.tests.factories import PlayerFactory
from apps.ratings.models import RatingChangeKind
from apps.ratings.tests.builders import saved_match
from apps.ratings.tests.factories import make_history, make_state

pytestmark = pytest.mark.django_db

# Signing in takes three: the session, the Account, and the session
# lifetime check on the Account. Then the Player with its Account and
# privacy, then the work: the page and its count, or the stats' two.
HISTORY_QUERIES = 6
STATS_QUERIES = 6
# Without the means, the stats skip the query over the other players.
STATS_QUERIES_WITHOUT_MEANS = 5


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


def signed_in(account: Any) -> Client:
    client = Client()
    client.force_login(account)
    return client


@pytest.fixture(params=[1, 4])
def player(request: pytest.FixtureRequest) -> Player:
    """A player with ``request.param`` singles and doubles matches, each
    with a live update history row, every other player rated."""
    subject = PlayerFactory.create()
    for _ in range(request.param):
        others = [PlayerFactory.create() for _ in range(3)]
        for other in others:
            make_state(other, rating_format=RatingFormat.DOUBLES)
        doubles, _ = saved_match(
            rating_format=RatingFormat.DOUBLES,
            players={Team.A: [subject, others[0]], Team.B: others[1:]},
        )
        single, _ = saved_match(
            match_format=MatchFormat.SINGLES,
            players={Team.A: [subject], Team.B: [PlayerFactory.create()]},
        )
        for match, rating_format in (
            (doubles, RatingFormat.DOUBLES),
            (single, RatingFormat.SINGLES),
        ):
            make_history(
                subject,
                kind=RatingChangeKind.LIVE_UPDATE,
                match=match,
                rating_format=rating_format,
                delta=0.1,
            )
    return subject


@pytest.mark.parametrize("own", [True, False])
def test_a_history_page_takes_a_fixed_number_of_queries(
    player: Player, own: bool, django_assert_num_queries: DjangoAssertNumQueries
) -> None:
    client = signed_in(player.account if own else UserFactory.create())

    with django_assert_num_queries(HISTORY_QUERIES):
        response = client.get(f"/api/v1/players/{player.public_code}/rating-history")

    assert response.status_code == 200


@pytest.mark.parametrize("own", [True, False])
def test_the_stats_take_a_fixed_number_of_queries(
    player: Player, own: bool, django_assert_num_queries: DjangoAssertNumQueries
) -> None:
    client = signed_in(player.account if own else UserFactory.create())

    with django_assert_num_queries(STATS_QUERIES):
        response = client.get(f"/api/v1/players/{player.public_code}/stats")

    body = response.json()
    assert body["stats"]["doubles"]["average_partner_rating"] is not None


def test_the_stats_without_means_take_one_query_fewer(
    player: Player, django_assert_num_queries: DjangoAssertNumQueries
) -> None:
    update_privacy(
        player=player,
        actor=player.account,
        changes={"match_history_visibility": Visibility.PRIVATE},
    )
    client = signed_in(UserFactory.create())

    with django_assert_num_queries(STATS_QUERIES_WITHOUT_MEANS):
        response = client.get(f"/api/v1/players/{player.public_code}/stats")

    assert response.json()["stats"]["doubles"]["average_partner_rating"] is None
