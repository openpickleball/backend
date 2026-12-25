"""Singles and doubles are the only official OPEN ratings (issue #499,
ADR 0103).

The mixed, men's, and women's doubles values are category stats. The
engine still computes them, and the app still gets them where it did,
but every rating item says whether it is official, and rankings exist
only for the two official ratings. The men's and women's doubles ranking
setting has nothing left to control, so the API no longer offers it.
Made-up data only.
"""

from collections.abc import Iterator
from typing import Any

import pytest
from django.core.cache import cache
from django.test import Client

from apps.exports.builder import build_export
from apps.matches.models import (
    OFFICIAL_RATING_FORMATS,
    OfficialRatingFormat,
    RatingFormat,
)
from apps.players.models import (
    DEPRECATED_PRIVACY_SETTINGS,
    PRIVACY_FIELDS,
    PlayerPrivacy,
    Visibility,
)
from apps.players.services import update_privacy
from apps.players.tests.factories import PlayerFactory
from apps.ratings.rankings import ranking_candidates
from apps.ratings.tests.factories import make_history, make_state
from apps.ratings.tests.test_partner_ratings import _get, _history_path, make_scene

pytestmark = pytest.mark.django_db

CATEGORY_FORMATS = (
    RatingFormat.MIXED_DOUBLES,
    RatingFormat.DOUBLES_MEN,
    RatingFormat.DOUBLES_WOMEN,
)


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


def _own_client(player: Any) -> Client:
    client = Client()
    client.force_login(player.account)
    return client


# The two official ratings


def test_the_official_formats_are_singles_and_doubles() -> None:
    assert set(OfficialRatingFormat.values) == {"singles", "doubles"}
    assert set(OfficialRatingFormat.values) == OFFICIAL_RATING_FORMATS
    assert set(RatingFormat.values) >= OFFICIAL_RATING_FORMATS
    for value in OfficialRatingFormat.values:
        assert OfficialRatingFormat(value).label == RatingFormat(value).label


# The official flag on each rating item


def test_own_ratings_say_which_are_official() -> None:
    player = PlayerFactory.create(gender_division="womens")
    for rating_format in RatingFormat.values:
        make_state(player, rating_format=rating_format)

    response = _own_client(player).get(f"/api/v1/players/{player.public_code}/ratings")

    assert response.status_code == 200
    ratings = response.json()["ratings"]
    assert set(ratings) == set(RatingFormat.values)
    for rating_format, item in ratings.items():
        assert item["official"] is (rating_format in OFFICIAL_RATING_FORMATS)


def test_own_rating_history_says_which_rows_are_official() -> None:
    player = PlayerFactory.create(gender_division="mens")
    for rating_format in RatingFormat.values:
        make_history(player, rating_format=rating_format)

    response = _own_client(player).get(
        f"/api/v1/players/{player.public_code}/rating-history"
    )

    assert response.status_code == 200
    items = response.json()["items"]
    assert {item["rating_format"] for item in items} == set(RatingFormat.values)
    for item in items:
        assert item["official"] is (item["rating_format"] in OFFICIAL_RATING_FORMATS)


def test_partner_ratings_are_official_and_never_a_category() -> None:
    scene = make_scene()

    response = _get(
        "/api/v1/partner/ratings", scene.token(), player=scene.player.public_code
    )

    assert response.status_code == 200
    ratings = response.json()["results"][0]["ratings"]
    assert set(ratings) == {"singles", "doubles"}
    assert all(item["official"] is True for item in ratings.values())


def test_partner_rating_history_is_official() -> None:
    scene = make_scene()
    for rating_format in RatingFormat.values:
        make_history(scene.player, rating_format=rating_format)

    response = _get(_history_path(scene.player.public_code), scene.token())

    assert response.status_code == 200
    items = response.json()["items"]
    assert {item["rating_format"] for item in items} == {"singles", "doubles"}
    assert all(item["official"] is True for item in items)


def test_the_data_export_says_which_ratings_are_official() -> None:
    player = PlayerFactory.create(gender_division="womens")
    for rating_format in RatingFormat.values:
        make_state(player, rating_format=rating_format)
        make_history(player, rating_format=rating_format)

    data = build_export(player.account).model_dump(mode="json")

    assert set(data["ratings"]) == set(RatingFormat.values)
    for rating_format, item in data["ratings"].items():
        assert item["official"] is (rating_format in OFFICIAL_RATING_FORMATS)
    assert len(data["rating_history"]) == len(RatingFormat.values)
    for row in data["rating_history"]:
        assert row["official"] is (row["rating_format"] in OFFICIAL_RATING_FORMATS)


# Rankings only for the official ratings


@pytest.mark.parametrize("rating_format", CATEGORY_FORMATS)
def test_a_category_ranking_is_refused(rating_format: str) -> None:
    viewer = PlayerFactory.create()
    ranked = PlayerFactory.create()
    make_state(ranked, rating_format=rating_format, established=True)

    response = _own_client(viewer).get(
        "/api/v1/rankings", {"rating_format": rating_format}
    )

    assert response.status_code == 422
    assert response.json()["code"] == "validation_error"


@pytest.mark.parametrize("rating_format", CATEGORY_FORMATS)
def test_ranking_candidates_refuse_a_category(rating_format: RatingFormat) -> None:
    with pytest.raises(ValueError, match=r"^Only singles and doubles have rankings\.$"):
        ranking_candidates(rating_format)


def test_the_old_division_setting_keeps_nobody_out_of_doubles() -> None:
    viewer = PlayerFactory.create()
    player = PlayerFactory.create()
    make_state(player, rating_format=RatingFormat.DOUBLES, established=True)
    PlayerPrivacy.objects.filter(player=player).update(
        division_ranking_visibility=Visibility.PRIVATE
    )

    response = _own_client(viewer).get("/api/v1/rankings", {"rating_format": "doubles"})

    assert response.status_code == 200
    codes = [entry["code"] for entry in response.json()["entries"]]
    assert codes == [player.public_code]


# The men's and women's doubles ranking setting is no longer offered


def test_the_division_ranking_setting_is_deprecated() -> None:
    assert "division_ranking_visibility" in DEPRECATED_PRIVACY_SETTINGS
    assert "division_ranking_visibility" not in PlayerPrivacy.SETTINGS
    assert "division_ranking_visibility" not in PRIVACY_FIELDS


def test_my_player_privacy_has_no_division_ranking_setting() -> None:
    player = PlayerFactory.create()

    response = _own_client(player).get("/api/v1/me/player")

    assert response.status_code == 200
    assert "division_ranking_visibility" not in response.json()["privacy"]


def test_sending_the_division_ranking_setting_is_refused() -> None:
    player = PlayerFactory.create()

    response = _own_client(player).patch(
        "/api/v1/me/player",
        {"privacy": {"division_ranking_visibility": "private"}},
        content_type="application/json",
    )

    assert response.status_code == 422
    fields = [error["field"] for error in response.json()["errors"]]
    assert any(field.endswith("division_ranking_visibility") for field in fields)
    privacy = PlayerPrivacy.objects.get(player=player)
    assert privacy.division_ranking_visibility == Visibility.SIGNED_IN


def test_update_privacy_refuses_the_division_ranking_setting() -> None:
    player = PlayerFactory.create()

    with pytest.raises(ValueError, match="Not a field that can be changed"):
        update_privacy(
            player=player,
            actor=player.account,
            changes={"division_ranking_visibility": Visibility.PRIVATE},
        )


def test_visible_to_refuses_the_division_ranking_setting() -> None:
    player = PlayerFactory.create()

    with pytest.raises(ValueError, match="is not a privacy setting"):
        player.privacy.visible_to("division_ranking_visibility", player.account)


def test_a_new_player_still_gets_the_old_column_written() -> None:
    adult = PlayerFactory.create()
    assert adult.privacy.division_ranking_visibility == Visibility.SIGNED_IN


# The OpenAPI document


@pytest.fixture(scope="module")
def document() -> dict[str, Any]:
    found: dict[str, Any] = Client().get("/api/v1/openapi.json").json()
    return found


@pytest.mark.parametrize(
    "name",
    [
        "RatingOut",
        "RatingHistoryItemOut",
        "PartnerRatingHistoryItemOut",
        "StoredRatingOut",
    ],
)
def test_every_rating_item_requires_official(
    document: dict[str, Any], name: str
) -> None:
    schema = document["components"]["schemas"][name]

    assert "official" in schema["required"]
    official = schema["properties"]["official"]
    assert official["type"] == "boolean"
    assert "category stat" in official["description"]


def test_the_partner_history_item_says_official_is_always_true(
    document: dict[str, Any],
) -> None:
    schema = document["components"]["schemas"]["PartnerRatingHistoryItemOut"]

    assert schema["properties"]["official"]["description"].startswith("Always true")


def test_rankings_take_only_the_official_formats(document: dict[str, Any]) -> None:
    operation = document["paths"]["/api/v1/rankings"]["get"]
    (parameter,) = [
        found for found in operation["parameters"] if found["name"] == "rating_format"
    ]
    schema = parameter["schema"]
    if "$ref" in schema:
        schema = document["components"]["schemas"][schema["$ref"].rsplit("/", 1)[-1]]

    assert schema["enum"] == ["singles", "doubles"]
