"""The reliability path on every current rating the API returns (#567, ADR 0163).

The stored path is served as it is, with the engine version stored on the
same row. Another viewer never gets it on a doubles category: its counts
and its date could be tied to matches and name the other players' gender
divisions (ADR 0073). A rating stored before the path has null. Made-up
data only.
"""

import json
from collections.abc import Iterator
from typing import Any

import pytest
from django.core.cache import cache
from django.db import connection
from django.test import Client, override_settings
from django.test.utils import CaptureQueriesContext

from apps.accounts.tests.factories import UserFactory
from apps.embed.views import CardRating
from apps.exports.builder import build_export
from apps.matches.models import RatingFormat
from apps.partners.scopes import Scope
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory
from apps.ratings import engine_adapter
from apps.ratings.models import RatingState
from apps.ratings.schemas import (
    PartnerRatingHistoryItemOut,
    RatingHistoryItemOut,
    StoredRatingOut,
)
from apps.ratings.tests.factories import (
    MADE_UP_ENGINE_VERSION,
    STORED_RELIABILITY_PATH,
    make_history,
    make_state,
)
from apps.ratings.tests.test_partner_ratings import _token, make_scene
from apps.webhooks.payloads import RatingUpdatedData

pytestmark = pytest.mark.django_db

SERVED = {**STORED_RELIABILITY_PATH, "engine_version": MADE_UP_ENGINE_VERSION}
OFFICIAL = {"singles", "doubles"}


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


def _signed_in(account: Any) -> Client:
    client = Client()
    client.force_login(account)
    return client


def _json(response: Any) -> Any:
    assert response.status_code == 200, response.content
    return response.json()


@pytest.fixture
def player() -> Player:
    """A player rated in every format, each rating with a path."""
    subject: Player = PlayerFactory.create(display_name="Quillon Adair")
    for rating_format in RatingFormat.values:
        make_state(
            subject,
            rating_format=rating_format,
            reliability_path=STORED_RELIABILITY_PATH,
        )
    return subject


def _lookup(client: Client, player: Player, **params: str) -> dict[str, Any]:
    body = _json(client.get(f"/api/v1/players/{player.public_code}/ratings", params))
    ratings: dict[str, Any] = body["ratings"]
    return ratings


# The rating lookup


def test_the_player_gets_the_path_on_every_format(player: Player) -> None:
    ratings = _lookup(_signed_in(player.account), player)

    assert set(ratings) == set(RatingFormat.values)
    for rating in ratings.values():
        assert rating["reliability_path"] == SERVED


@pytest.mark.parametrize("preview", [False, True])
def test_another_viewer_gets_no_path_on_a_category(
    player: Player, preview: bool
) -> None:
    # The preview answers the player as it answers anyone else.
    viewer = player.account if preview else UserFactory.create()
    params = {"view_as": "signed_in"} if preview else {}

    ratings = _lookup(_signed_in(viewer), player, **params)

    assert set(ratings) > OFFICIAL
    for rating_format, rating in ratings.items():
        shown = rating_format in OFFICIAL
        assert rating["reliability_path"] == (SERVED if shown else None)


def test_a_rating_stored_before_the_path_has_null() -> None:
    old = PlayerFactory.create()
    make_state(old, rating_format="singles")

    ratings = _lookup(_signed_in(old.account), old)

    assert ratings["singles"]["reliability_path"] is None
    assert ratings["singles"]["reliability"] == 41.5


def test_a_count_the_engine_could_not_give_is_null() -> None:
    capped = PlayerFactory.create()
    changes = {
        "matches_needed_new_contacts": None,
        "matches_needed_same_contacts": None,
        "connectivity_capped": True,
    }
    make_state(
        capped,
        rating_format="singles",
        reliability_path=STORED_RELIABILITY_PATH | changes,
    )

    ratings = _lookup(_signed_in(capped.account), capped)

    assert ratings["singles"]["reliability_path"] == SERVED | changes


def test_the_engine_version_is_the_stored_one(player: Player) -> None:
    assert engine_adapter.engine_version() != MADE_UP_ENGINE_VERSION

    ratings = _lookup(_signed_in(UserFactory.create()), player)

    path = ratings["doubles"]["reliability_path"]
    assert path["engine_version"] == MADE_UP_ENGINE_VERSION


# Every other surface with a current rating


def test_player_search_shows_the_path(player: Player) -> None:
    for viewer, formats in (
        (UserFactory.create(), OFFICIAL),
        (player.account, set(RatingFormat.values)),
    ):
        body = _json(_signed_in(viewer).get("/api/v1/players/search", {"q": "Quillon"}))

        (item,) = body["items"]
        assert set(item["ratings"]) == formats
        for rating in item["ratings"].values():
            assert rating["reliability_path"] == SERVED


@override_settings(MATCH_PREDICTIONS_ENABLED=True)
def test_a_prediction_shows_each_players_path() -> None:
    labels = engine_adapter.live_config()
    players = [PlayerFactory.create(), PlayerFactory.create()]
    for each in players:
        make_state(
            each,
            rating_format="singles",
            engine_version=engine_adapter.engine_version(),
            config_version=labels.config_version,
            params_version=labels.params_version,
            parameter_fingerprint=labels.parameter_fingerprint,
            reliability_path=STORED_RELIABILITY_PATH,
        )

    body = _json(
        _signed_in(players[0].account).get(
            "/api/v1/me/match-prediction",
            {
                "format": "singles",
                "team": [players[0].public_code],
                "opponents": [players[1].public_code],
            },
        )
    )

    assert len(body["players"]) == 2
    for item in body["players"]:
        assert item["rating"]["reliability_path"] == {
            **STORED_RELIABILITY_PATH,
            "engine_version": engine_adapter.engine_version(),
        }


def test_a_ranking_shows_the_path_in_the_same_queries() -> None:
    client = _signed_in(UserFactory.create())
    for path in (STORED_RELIABILITY_PATH, None):
        make_state(
            PlayerFactory.create(),
            established=True,
            reliability=70.0,
            rating=4.0 if path else 3.0,
            reliability_path=path,
        )

    with CaptureQueriesContext(connection) as queries:
        body = _json(client.get("/api/v1/rankings", {"rating_format": "doubles"}))

    assert [entry["reliability_path"] for entry in body["entries"]] == [SERVED, None]
    # One read of the ratings: a column left out of only() would load per row.
    rating_reads = [q for q in queries if 'FROM "ratings_ratingstate"' in q["sql"]]
    assert len(rating_reads) == 1


def test_the_partner_reads_show_the_path() -> None:
    scene = make_scene()
    code = scene.player.public_code
    for state in RatingState.objects.filter(player=scene.player):
        state.reliability_path = STORED_RELIABILITY_PATH
        state.save()
    client = Client()
    headers = {
        "Authorization": f"Bearer {_token(scene.application, Scope.RATINGS_READ)}"
    }

    by_query = _json(
        client.get("/api/v1/partner/ratings", {"player": code}, headers=headers)
    )
    by_body = _json(
        client.post(
            "/api/v1/partner/ratings/lookup",
            {"player": [code]},
            content_type="application/json",
            headers=headers,
        )
    )
    one = _json(client.get(f"/api/v1/partner/players/{code}/ratings", headers=headers))

    for found in (by_query["results"][0], by_body["results"][0], one):
        assert set(found["ratings"]) == OFFICIAL
        for rating in found["ratings"].values():
            assert rating["reliability_path"] == SERVED


def test_the_export_has_the_path_in_every_format(player: Player) -> None:
    ratings = json.loads(build_export(player.account).model_dump_json())["ratings"]

    assert set(ratings) == set(RatingFormat.values)
    for rating in ratings.values():
        assert rating["reliability_path"] == SERVED


# Where it is not


def test_a_history_item_has_no_path(player: Player) -> None:
    make_history(player)

    body = _json(
        _signed_in(player.account).get(
            f"/api/v1/players/{player.public_code}/rating-history"
        )
    )

    assert len(body["items"]) == 1
    assert "reliability_path" not in body["items"][0]


def test_history_recaps_webhooks_and_the_card_have_no_path() -> None:
    for schema in (
        RatingHistoryItemOut,
        PartnerRatingHistoryItemOut,
        StoredRatingOut,
        RatingUpdatedData,
    ):
        assert "reliability_path" not in schema.model_fields
    assert "reliability_path" not in CardRating.__dataclass_fields__


# The OpenAPI document


def test_the_document_says_what_the_counts_are() -> None:
    schemas = _json(Client().get("/api/v1/openapi.json"))["components"]["schemas"]

    for name in ("RatingOut", "LookupRatingOut", "RankingEntryOut"):
        assert "reliability_path" in schemas[name]["required"]
        text = schemas[name]["properties"]["reliability_path"]["description"]
        assert "estimate" in text
        assert "Null for a rating stored before" in text
    path = schemas["ReliabilityPathOut"]
    assert set(path["required"]) == set(path["properties"]) == set(SERVED)
    for name in ("matches_needed_new_contacts", "matches_needed_same_contacts"):
        text = path["properties"][name]["description"]
        assert "estimate" in text
        assert "Null when" in text
    assert "0 for an established" in " ".join(path["description"].split())
    assumed = schemas["AssumedMatchOut"]
    assert set(assumed["required"]) == set(STORED_RELIABILITY_PATH["assumed_match"])
