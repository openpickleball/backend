"""The partner batch rating lookup by body (#83):
POST /api/v1/partner/ratings/lookup.

The same lookup as ``GET /api/v1/partner/ratings``, with the values in a
JSON body, so long platform player IDs need not fit in a request line.
The rules and the answer are the GET's; refusals are located under
``body``. Made-up data only.
"""

from collections.abc import Iterator
from typing import TYPE_CHECKING, Any

import pytest
from django.core.cache import cache
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext

from apps.accounts.tests.factories import UserFactory
from apps.partners.scopes import Scope
from apps.partners.tests.factories import PartnerApplicationFactory
from apps.players.tests.factories import PlayerFactory
from apps.public_ids.codes import CodeType, generate
from apps.ratings.schemas import PartnerRatingsLookupIn
from apps.ratings.tests.factories import make_state
from apps.ratings.tests.test_partner_ratings import (
    BATCH,
    ORGANIZER_MESSAGE,
    UNAVAILABLE,
    Scene,
    _foreign_organizer,
    _found_item,
    _get,
    _malformed_organizer,
    _not_found_item,
    _private,
    _token,
    _unknown_organizer,
    _values,
    make_scene,
)

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse as Response

pytestmark = pytest.mark.django_db

LOOKUP = "/api/v1/partner/ratings/lookup"


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    # The partner throttle's counters live in the cache.
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def scene() -> Scene:
    return make_scene()


def _post(raw: str | None, body: Any) -> "Response":
    headers = {} if raw is None else {"Authorization": f"Bearer {raw}"}
    return Client().post(LOOKUP, body, content_type="application/json", headers=headers)


def _error(response: "Response") -> dict[str, Any]:
    assert response.status_code == 422
    (item,) = response.json()["errors"]
    error: dict[str, Any] = item
    return error


# The answer


def test_the_post_answers_like_the_get(scene: Scene) -> None:
    other = PlayerFactory.create()
    make_state(other)
    scene.link(other, "made-up-platform-b1")
    hidden = _private()
    make_state(hidden)
    raw = scene.token()
    codes = [generate(CodeType.PLAYER), scene.player.public_code, hidden.public_code]
    ids = ["made-up-platform-b1", "made-up-platform-none"]

    by_body = _post(
        raw,
        {
            "player": codes,
            "platform_player_id": ids,
            "organizer": scene.organizer.public_code,
        },
    )
    by_query = _get(
        BATCH,
        raw,
        player=codes,
        platform_player_id=ids,
        organizer=scene.organizer.public_code,
    )

    assert by_body.status_code == by_query.status_code == 200
    assert by_body.json() == by_query.json()
    assert by_body.json()["results"][1] == _found_item(
        scene.player, sent=scene.player.public_code
    )
    assert by_body.json()["results"][3] == _found_item(
        other, platform_player_id="made-up-platform-b1"
    )


def test_codes_alone_need_no_other_key(scene: Scene) -> None:
    response = _post(scene.token(), {"player": [scene.player.public_code]})

    assert response.status_code == 200
    assert response.json()["results"][0]["found"] is True


@pytest.mark.parametrize("make", UNAVAILABLE)
def test_an_unavailable_player_is_answered_like_an_unknown_one(
    scene: Scene, make: Any
) -> None:
    hidden = make()
    make_state(hidden)

    body = _post(scene.token(), {"player": [hidden.public_code]}).json()

    assert body["results"] == [_not_found_item(player=hidden.public_code)]


def test_100_long_platform_ids_answer_200(scene: Scene) -> None:
    ids = [f"{index:03d}" + "x" * 125 for index in range(100)]
    player = PlayerFactory.create()
    make_state(player)
    scene.link(player, ids[42])

    response = _post(
        scene.token(),
        {"platform_player_id": ids, "organizer": scene.organizer.public_code},
    )

    assert response.status_code == 200
    results = response.json()["results"]
    assert len(results) == 100
    assert all(len(item["platform_player_id"]) == 128 for item in results)
    assert [item["found"] for item in results].count(True) == 1
    assert results[42]["code"] == player.public_code


# Request shape


def test_100_values_answer_200(scene: Scene) -> None:
    response = _post(scene.token(), {"player": _values(100)})

    assert response.status_code == 200
    assert len(response.json()["results"]) == 100


def test_101_values_are_a_422_on_the_body(scene: Scene) -> None:
    response = _post(
        scene.token(),
        {
            "player": [scene.player.public_code] * 60,
            "platform_player_id": ["made-up-platform-b2"] * 41,
            "organizer": scene.organizer.public_code,
        },
    )

    error = _error(response)
    assert error == {
        "field": "body",
        "code": "too_long",
        "message": "Enter at most 100 players and platform player IDs in total.",
    }


def test_a_huge_body_is_refused_by_its_count(scene: Scene) -> None:
    response = _post(scene.token(), {"platform_player_id": [""] * 5000})

    error = _error(response)
    assert error["field"] == "body"
    assert error["code"] == "too_long"


@pytest.mark.parametrize("body", [{}, {"player": [], "platform_player_id": []}])
def test_no_value_is_a_422_on_the_body(scene: Scene, body: dict[str, Any]) -> None:
    error = _error(_post(scene.token(), body))

    assert error == {
        "field": "body",
        "code": "too_short",
        "message": "Enter at least one player or platform player ID.",
    }


def test_a_platform_id_without_an_organizer_is_a_422(scene: Scene) -> None:
    response = _post(scene.token(), {"platform_player_id": ["made-up-platform-b3"]})

    error = _error(response)
    assert error["field"] == "body.organizer"
    assert error["code"] == "missing"
    assert "made-up-platform-b3" not in response.content.decode()


@pytest.mark.parametrize(
    "organizer", [_foreign_organizer, _unknown_organizer, _malformed_organizer]
)
@pytest.mark.parametrize("with_ids", [True, False])
def test_an_organizer_that_does_not_act_for_the_application_is_one_422(
    scene: Scene, organizer: Any, with_ids: bool
) -> None:
    scene.link(scene.player, "made-up-platform-b4")
    value = organizer()
    body: dict[str, Any] = {"organizer": value}
    if with_ids:
        body["platform_player_id"] = ["made-up-platform-b4"]
    else:
        body["player"] = [scene.player.public_code]

    with CaptureQueriesContext(connection) as queries:
        response = _post(scene.token(), body)

    assert _error(response) == {
        "field": "body.organizer",
        "code": "invalid",
        "message": ORGANIZER_MESSAGE,
    }
    assert value not in response.content.decode()
    sql = " ".join(query["sql"] for query in queries.captured_queries)
    assert "platform_links_platformplayerlink" not in sql
    assert "players_player" not in sql


@pytest.mark.parametrize("value", ["", " padded-b5 ", "x" * 129, "bad\x00b5"])
def test_a_malformed_platform_id_is_a_422_that_never_repeats_it(
    scene: Scene, value: str
) -> None:
    response = _post(
        scene.token(),
        {
            "platform_player_id": ["made-up-platform-b6", value],
            "organizer": scene.organizer.public_code,
        },
    )

    error = _error(response)
    assert error["field"] == "body.platform_player_id.1"
    if value.strip():
        assert value.strip() not in response.content.decode()


# A fixed number of queries


def _query_count(raw: str, body: dict[str, Any]) -> int:
    with CaptureQueriesContext(connection) as queries:
        response = _post(raw, body)
    assert response.status_code == 200
    return len(queries.captured_queries)


def test_the_post_runs_a_fixed_number_of_queries(scene: Scene) -> None:
    raw = scene.token()
    many = [PlayerFactory.create() for _ in range(99)]
    for player in many:
        make_state(player)
    hidden = [_private() for _ in range(100)]
    linked_hidden = _private()
    make_state(linked_hidden)
    scene.link(linked_hidden, "made-up-platform-b7")
    organizer = scene.organizer.public_code

    one = _query_count(raw, {"player": [scene.player.public_code]})
    hundred = _query_count(
        raw, {"player": [scene.player.public_code, *(p.public_code for p in many)]}
    )
    none_shown = _query_count(raw, {"player": [p.public_code for p in hidden]})
    unknown = _query_count(raw, {"player": _values(100)})
    by_id_hidden = _query_count(
        raw, {"platform_player_id": ["made-up-platform-b7"], "organizer": organizer}
    )
    by_id_unknown = _query_count(
        raw, {"platform_player_id": ["made-up-platform-b8"], "organizer": organizer}
    )

    assert one == hundred == none_shown == unknown
    assert by_id_hidden == by_id_unknown


# Auth and scope


def test_a_token_without_ratings_read_gets_403(scene: Scene) -> None:
    response = _post(
        scene.token(Scope.WEBHOOKS_MANAGE), {"player": [scene.player.public_code]}
    )

    assert response.status_code == 403
    assert response.json()["code"] == "insufficient_scope"


@pytest.mark.parametrize("unapproved", [False, True])
def test_a_missing_or_unusable_token_gets_401(scene: Scene, unapproved: bool) -> None:
    raw = _token(PartnerApplicationFactory.create()) if unapproved else None

    response = _post(raw, {"player": [scene.player.public_code]})

    assert response.status_code == 401
    assert response.json()["code"] == "unauthorized"
    assert "WWW-Authenticate" in response.headers


def test_a_signed_in_account_cannot_use_it(scene: Scene) -> None:
    client = Client()
    client.force_login(UserFactory.create())

    response = client.post(
        LOOKUP,
        {"player": [scene.player.public_code]},
        content_type="application/json",
    )

    assert response.status_code in {401, 403}


# Body shape edges


@pytest.mark.parametrize("key", ["player", "platform_player_id"])
def test_a_null_list_counts_as_empty(scene: Scene, key: str) -> None:
    body: dict[str, Any] = (
        {"player": None}
        if key == "player"
        else {"player": [scene.player.public_code], key: None}
    )

    response = _post(scene.token(), body)

    if key == "player":
        assert _error(response) == {
            "field": "body",
            "code": "too_short",
            "message": "Enter at least one player or platform player ID.",
        }
    else:
        assert response.status_code == 200
        assert response.json()["results"][0]["found"] is True


def test_null_lists_with_values_answer_like_missing_ones(scene: Scene) -> None:
    raw = scene.token()

    with_null = _post(
        raw, {"player": [scene.player.public_code], "platform_player_id": None}
    )
    without = _post(raw, {"player": [scene.player.public_code]})

    assert with_null.status_code == without.status_code == 200
    assert with_null.json() == without.json()


def test_an_empty_body_is_the_no_value_422(scene: Scene) -> None:
    response = Client().post(
        LOOKUP,
        b"",
        content_type="application/json",
        headers={"Authorization": f"Bearer {scene.token()}"},
    )

    assert _error(response) == {
        "field": "body",
        "code": "too_short",
        "message": "Enter at least one player or platform player ID.",
    }


@pytest.mark.parametrize("value", [123, ["G-made-up"], {"code": "x"}, True])
def test_a_non_string_organizer_is_the_one_organizer_422(
    scene: Scene, value: Any
) -> None:
    response = _post(
        scene.token(), {"player": [scene.player.public_code], "organizer": value}
    )

    assert _error(response) == {
        "field": "body.organizer",
        "code": "invalid",
        "message": ORGANIZER_MESSAGE,
    }
    assert "G-made-up" not in response.content.decode()


def test_an_unknown_key_is_a_422(scene: Scene) -> None:
    response = _post(
        scene.token(),
        {
            "player": [scene.player.public_code],
            "platform_player_ids": ["made-up-platform-typo"],
        },
    )

    error = _error(response)
    assert error["field"] == "body.platform_player_ids"
    assert error["code"] == "extra_forbidden"
    assert "made-up-platform-typo" not in response.content.decode()


def test_the_body_lists_document_their_limit() -> None:
    schema = PartnerRatingsLookupIn.model_json_schema()

    assert schema["properties"]["player"]["maxItems"] == 100
    assert schema["properties"]["platform_player_id"]["maxItems"] == 100
    assert schema.get("additionalProperties") is False
