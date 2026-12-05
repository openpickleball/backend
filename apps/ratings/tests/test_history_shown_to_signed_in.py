"""Ratings, rating history, and records shown to every signed-in Account
(issue #459, ADR 0097).

A player's current ratings and rating history are shown to every
signed-in, active Account while the player's Account is active, players
aged 13 to 17 included. A live update names its match as ADR 0073 says,
with no setting read: a confirmed singles match whose other players'
Accounts are active. Stats means, partner records, and head-to-head
records still need ``stats_visibility``, and no longer read
``match_history_visibility``. Rankings no longer read
``rating_visibility``; a player aged 13 to 17 stays out of every ranking
through ``ranking_visibility``, which they cannot widen before 18. Player
search shows another player's singles and doubles ratings with no setting
read. Partner reads do not change: a player aged 13 to 17 is still
answered like an unknown player. Signed-out requests still get 401.
Made-up data only.
"""

from collections.abc import Iterator
from typing import Any

import pytest
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import Client

from apps.accounts.tests.factories import UserFactory
from apps.matches.models import Match, MatchFormat, RatingFormat, Team
from apps.players.models import Player, PlayerPrivacy, Visibility
from apps.players.tests.factories import PlayerFactory
from apps.ratings.models import RatingChangeKind
from apps.ratings.tests.builders import saved_match
from apps.ratings.tests.factories import make_history, make_state

pytestmark = pytest.mark.django_db

NOT_FOUND = {"code": "not_found", "message": "Not found.", "errors": []}


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


def signed_in(account: Any) -> Client:
    client = Client()
    client.force_login(account)
    return client


def _deprecated(player: Player, **values: str) -> None:
    PlayerPrivacy.objects.filter(player=player).update(**values)


@pytest.fixture
def minor() -> Player:
    player: Player = PlayerFactory.create(minor=True)
    make_state(player, rating_format=RatingFormat.SINGLES, rating=3.5)
    make_history(player, rating_format=RatingFormat.SINGLES)
    return player


# Current ratings and rating history


def test_another_account_sees_a_minors_ratings(minor: Player) -> None:
    response = signed_in(UserFactory.create()).get(
        f"/api/v1/players/{minor.public_code}/ratings"
    )

    assert response.status_code == 200
    assert set(response.json()["ratings"]) == {"singles"}
    assert response.json()["ratings"]["singles"]["rating"] == 3.5


def test_another_account_sees_a_minors_rating_history(minor: Player) -> None:
    response = signed_in(UserFactory.create()).get(
        f"/api/v1/players/{minor.public_code}/rating-history"
    )

    assert response.status_code == 200
    assert response.json()["count"] == 1


@pytest.mark.parametrize("path", ["ratings", "rating-history"])
def test_signed_out_still_gets_401(minor: Player, path: str) -> None:
    response = Client().get(f"/api/v1/players/{minor.public_code}/{path}")

    assert response.status_code == 401


@pytest.mark.parametrize("path", ["ratings", "rating-history"])
def test_an_inactive_player_is_still_the_unknown_404(minor: Player, path: str) -> None:
    get_user_model().objects.filter(pk=minor.account_id).update(is_active=False)

    response = signed_in(UserFactory.create()).get(
        f"/api/v1/players/{minor.public_code}/{path}"
    )

    assert response.status_code == 404
    assert response.json() == NOT_FOUND


@pytest.mark.parametrize("path", ["ratings", "rating-history"])
def test_the_deprecated_columns_no_longer_hide_anything(path: str) -> None:
    adult = PlayerFactory.create()
    make_state(adult)
    make_history(adult)
    _deprecated(
        adult,
        rating_visibility=Visibility.PRIVATE,
        rating_history_visibility=Visibility.PRIVATE,
    )

    response = signed_in(UserFactory.create()).get(
        f"/api/v1/players/{adult.public_code}/{path}"
    )

    assert response.status_code == 200


# The match behind a history item (ADR 0073)


def _singles_against(player: Player, opponent: Player) -> Match:
    played, _ = saved_match(
        match_format=MatchFormat.SINGLES,
        players={Team.A: [player], Team.B: [opponent]},
        games=((11, 4),),
    )
    make_history(
        player,
        kind=RatingChangeKind.LIVE_UPDATE,
        match=played,
        rating_format=RatingFormat.SINGLES,
        delta=0.05,
    )
    return played


def _code_seen(account: Any, player: Player) -> str | None:
    body = (
        signed_in(account)
        .get(f"/api/v1/players/{player.public_code}/rating-history")
        .json()
    )
    (item,) = body["items"]
    found: str | None = item["match"]
    return found


def test_the_code_of_a_singles_match_against_a_minor_is_shown() -> None:
    player = PlayerFactory.create()
    opponent = PlayerFactory.create(minor=True)
    played = _singles_against(player, opponent)

    assert _code_seen(UserFactory.create(), player) == played.public_code


def test_the_code_is_shown_whatever_the_deprecated_columns_say() -> None:
    player = PlayerFactory.create()
    opponent = PlayerFactory.create()
    played = _singles_against(player, opponent)
    for each in (player, opponent):
        _deprecated(
            each,
            match_history_visibility=Visibility.PRIVATE,
            rating_history_visibility=Visibility.PRIVATE,
            rating_visibility=Visibility.PRIVATE,
        )

    assert _code_seen(UserFactory.create(), player) == played.public_code


def test_no_code_while_the_opponents_account_is_inactive() -> None:
    player = PlayerFactory.create()
    opponent = PlayerFactory.create()
    _singles_against(player, opponent)
    get_user_model().objects.filter(pk=opponent.account_id).update(is_active=False)

    assert _code_seen(UserFactory.create(), player) is None


# Stats means, partner records, and head-to-head (ADR 0073, ADR 0078)


@pytest.fixture
def doubles_player() -> Player:
    """A player with one counted doubles match, every other player rated,
    whose deprecated match history column is private."""
    subject = PlayerFactory.create()
    others = [PlayerFactory.create() for _ in range(3)]
    for other, rating in zip(others, (3.25, 4.0, 4.5), strict=True):
        make_state(other, rating_format=RatingFormat.DOUBLES, rating=rating)
    saved_match(
        rating_format=RatingFormat.DOUBLES,
        players={Team.A: [subject, others[0]], Team.B: others[1:]},
    )
    _deprecated(
        subject,
        match_history_visibility=Visibility.PRIVATE,
        rating_visibility=Visibility.PRIVATE,
    )
    for other in others:
        _deprecated(other, rating_visibility=Visibility.PRIVATE)
    return subject


def test_stats_means_ignore_the_deprecated_columns(doubles_player: Player) -> None:
    body = (
        signed_in(UserFactory.create())
        .get(f"/api/v1/players/{doubles_player.public_code}/stats")
        .json()
    )

    doubles = body["stats"]["doubles"]
    assert doubles["average_partner_rating"] == pytest.approx(3.25)
    assert doubles["average_opponent_rating"] == pytest.approx(4.25)


def test_partner_records_ignore_the_deprecated_column(doubles_player: Player) -> None:
    response = signed_in(UserFactory.create()).get(
        f"/api/v1/players/{doubles_player.public_code}/stats/partners"
    )

    assert response.status_code == 200
    assert len(response.json()["partners"]) == 1


def test_head_to_head_ignores_the_deprecated_column(doubles_player: Player) -> None:
    opponent = PlayerFactory.create()
    _deprecated(opponent, match_history_visibility=Visibility.PRIVATE)

    response = signed_in(UserFactory.create()).get(
        f"/api/v1/players/{doubles_player.public_code}/stats/head-to-head/"
        f"{opponent.public_code}"
    )

    assert response.status_code == 200


@pytest.mark.parametrize("path", ["stats", "stats/partners"])
def test_private_stats_still_get_the_unknown_404(
    doubles_player: Player, path: str
) -> None:
    _deprecated(doubles_player, stats_visibility=Visibility.PRIVATE)

    response = signed_in(UserFactory.create()).get(
        f"/api/v1/players/{doubles_player.public_code}/{path}"
    )

    assert response.status_code == 404
    assert response.json() == NOT_FOUND


def test_head_to_head_still_needs_both_stats_settings(doubles_player: Player) -> None:
    opponent = PlayerFactory.create()
    _deprecated(opponent, stats_visibility=Visibility.PRIVATE)

    response = signed_in(UserFactory.create()).get(
        f"/api/v1/players/{doubles_player.public_code}/stats/head-to-head/"
        f"{opponent.public_code}"
    )

    assert response.status_code == 404


# Rankings (ADR 0077)


def _ranking_codes(rating_format: str = "doubles") -> list[str]:
    response = signed_in(UserFactory.create()).get(
        "/api/v1/rankings", {"rating_format": rating_format}
    )
    assert response.status_code == 200
    return [entry["code"] for entry in response.json()["entries"]]


def _established(player: Player) -> None:
    make_state(player, rating_format=RatingFormat.DOUBLES, established=True)


def test_rankings_ignore_the_deprecated_rating_visibility() -> None:
    adult = PlayerFactory.create()
    _established(adult)
    _deprecated(adult, rating_visibility=Visibility.PRIVATE)

    assert _ranking_codes() == [adult.public_code]


def test_a_minor_never_appears_even_with_the_deprecated_column_raised() -> None:
    minor = PlayerFactory.create(minor=True)
    _established(minor)
    _deprecated(minor, rating_visibility=Visibility.SIGNED_IN)

    assert _ranking_codes() == []


# Player search


def test_search_shows_a_players_ratings_whatever_the_deprecated_column() -> None:
    adult = PlayerFactory.create(first_name="Quillon", last_name="Made")
    make_state(adult, rating_format=RatingFormat.SINGLES, rating=4.0)
    _deprecated(adult, rating_visibility=Visibility.PRIVATE)

    response = signed_in(UserFactory.create()).get(
        "/api/v1/players/search", {"q": "quillon"}
    )

    (item,) = response.json()["items"]
    assert item["code"] == adult.public_code
    assert set(item["ratings"]) == {"singles"}
