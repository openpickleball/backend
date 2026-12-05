"""Review fix (issue #459): category ratings follow the gender division
setting, and a Player with no privacy row stays out.

A rating in ``mixed_doubles``, ``doubles_men``, or ``doubles_women``
names the player's gender division (ADR 0024). Since ADR 0097 every
signed-in Account sees a player's current ratings and rating history, so
another Account gets those category formats only while the player's
``gender_division_visibility`` shows it the division; otherwise only
``singles`` and ``doubles`` (``SHARED_KEYS``), filtered in SQL, so a
history page's ``count`` never counts a hidden row. The player always
sees every format. No age is read.

A Player with no ``PlayerPrivacy`` row fails closed: their rating goes
into no mean and no history match code names a match against them.
Made-up data only.
"""

from collections.abc import Iterator
from typing import Any

import pytest
from django.core.cache import cache
from django.test import Client
from pytest_django import DjangoAssertNumQueries

from apps.accounts.tests.factories import UserFactory
from apps.matches.models import MatchFormat, RatingFormat, Team
from apps.players.models import GenderDivision, Player, Visibility
from apps.players.services import update_privacy
from apps.players.tests.factories import PlayerFactory
from apps.ratings.models import RatingChangeKind
from apps.ratings.tests.builders import saved_match
from apps.ratings.tests.factories import make_history, make_state

pytestmark = pytest.mark.django_db

FORMATS = (RatingFormat.SINGLES, RatingFormat.DOUBLES, RatingFormat.DOUBLES_WOMEN)
SHARED = {"singles", "doubles"}
EVERY = {"singles", "doubles", "doubles_women"}
# Signing in takes three, then the Player with its Account and privacy,
# then the work: the states, or the history page and its count.
RATINGS_QUERIES = 5
HISTORY_QUERIES = 6


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


def signed_in(account: Any) -> Client:
    client = Client()
    client.force_login(account)
    return client


def rated(**kwargs: Any) -> Player:
    """A women's player with a rating and a history row in each format."""
    player: Player = PlayerFactory.create(
        gender_division=GenderDivision.WOMENS, **kwargs
    )
    for rating_format in FORMATS:
        make_state(player, rating_format=rating_format)
        make_history(player, rating_format=rating_format)
    return player


def ratings_seen(account: Any, player: Player) -> set[str]:
    body = signed_in(account).get(f"/api/v1/players/{player.public_code}/ratings")
    assert body.status_code == 200
    return set(body.json()["ratings"])


def history_seen(account: Any, player: Player) -> tuple[set[str], int]:
    body = signed_in(account).get(
        f"/api/v1/players/{player.public_code}/rating-history"
    )
    assert body.status_code == 200
    found = body.json()
    return {item["rating_format"] for item in found["items"]}, found["count"]


def test_another_account_gets_no_category_of_a_minor() -> None:
    minor = rated(minor=True)
    viewer = UserFactory.create()

    assert ratings_seen(viewer, minor) == SHARED
    assert history_seen(viewer, minor) == (SHARED, 2)


def test_the_minor_sees_every_format() -> None:
    minor = rated(minor=True)

    assert ratings_seen(minor.account, minor) == EVERY
    assert history_seen(minor.account, minor) == (EVERY, 3)


def test_another_account_sees_an_adults_shown_category() -> None:
    adult = rated()
    viewer = UserFactory.create()

    assert ratings_seen(viewer, adult) == EVERY
    assert history_seen(viewer, adult) == (EVERY, 3)


def test_an_adult_who_hides_the_division_hides_the_category() -> None:
    adult = rated()
    update_privacy(
        player=adult,
        actor=adult.account,
        changes={"gender_division_visibility": Visibility.PRIVATE},
    )
    viewer = UserFactory.create()

    assert ratings_seen(viewer, adult) == SHARED
    assert history_seen(viewer, adult) == (SHARED, 2)
    assert ratings_seen(adult.account, adult) == EVERY


@pytest.mark.parametrize("hidden", [True, False])
def test_the_query_counts_stay_fixed(
    hidden: bool, django_assert_num_queries: DjangoAssertNumQueries
) -> None:
    player = rated(minor=hidden)
    client = signed_in(UserFactory.create())

    with django_assert_num_queries(RATINGS_QUERIES):
        client.get(f"/api/v1/players/{player.public_code}/ratings")
    with django_assert_num_queries(HISTORY_QUERIES):
        client.get(f"/api/v1/players/{player.public_code}/rating-history")


# A Player with no privacy row fails closed


def _no_privacy_row() -> Player:
    player: Player = Player.objects.create(
        account=UserFactory.create(),
        display_name="Raw N.",
        birth_year=1990,
        birth_month=1,
        gender_division=GenderDivision.MENS,
    )
    return player


def test_no_code_against_a_player_with_no_privacy_row() -> None:
    player = PlayerFactory.create()
    played, _ = saved_match(
        match_format=MatchFormat.SINGLES,
        players={Team.A: [player], Team.B: [_no_privacy_row()]},
        games=((11, 4),),
    )
    make_history(
        player,
        kind=RatingChangeKind.LIVE_UPDATE,
        match=played,
        rating_format=RatingFormat.SINGLES,
        delta=0.05,
    )

    body = (
        signed_in(UserFactory.create())
        .get(f"/api/v1/players/{player.public_code}/rating-history")
        .json()
    )

    assert body["items"][0]["match"] is None


def test_a_player_with_no_privacy_row_goes_into_no_mean() -> None:
    subject = PlayerFactory.create()
    raw = _no_privacy_row()
    make_state(raw, rating_format=RatingFormat.DOUBLES, rating=2.0)
    opponents = [PlayerFactory.create() for _ in range(2)]
    for other in opponents:
        make_state(other, rating_format=RatingFormat.DOUBLES, rating=4.0)
    saved_match(
        rating_format=RatingFormat.DOUBLES,
        players={Team.A: [subject, raw], Team.B: opponents},
    )

    body = (
        signed_in(UserFactory.create())
        .get(f"/api/v1/players/{subject.public_code}/stats")
        .json()
    )

    doubles = body["stats"]["doubles"]
    assert doubles["average_partner_rating"] is None
    assert doubles["average_opponent_rating"] == pytest.approx(4.0)
