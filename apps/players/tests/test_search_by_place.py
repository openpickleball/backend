"""Player search by region and city at /api/v1/players/search (issue #384).

A region, and a city in it, find players with no name given. Only players
who are in search and show their city and region to signed-in players can
match, so no answer says where a player who hid their place lives. The
throttle's place window is tested in ``test_search_throttle.py``. Made-up
data only.
"""

from collections.abc import Iterator
from typing import Any

import pytest
from django.core.cache import cache
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext

from apps.accounts.tests.factories import UserFactory
from apps.players.models import Player, PlayerPrivacy, Visibility
from apps.players.tests.factories import PlayerFactory
from apps.ratings.tests.factories import make_state

pytestmark = pytest.mark.django_db

SEARCH = "/api/v1/players/search"
REGION = "Quillshire"
CITY = "Marrowby"
OTHER_REGION = "Vandermark"
OTHER_CITY = "Tolliver Bay"


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    # Throttle counters live in the cache.
    cache.clear()
    yield
    cache.clear()


def signed_in(account: Any) -> Client:
    client = Client()
    client.force_login(account)
    return client


@pytest.fixture
def viewer() -> Client:
    return signed_in(UserFactory.create())


def search(client: Client, **params: Any) -> Any:
    return client.get(SEARCH, params)


def names(response: Any) -> list[str]:
    assert response.status_code == 200, response.content
    return [item["display_name"] for item in response.json()["items"]]


def errors(response: Any) -> list[tuple[str, str]]:
    assert response.status_code == 422, response.content
    return [(error["field"], error["code"]) for error in response.json()["errors"]]


def living(name: str, region: str = REGION, city: str = CITY, **kwargs: Any) -> Player:
    player: Player = PlayerFactory.create(
        display_name=name, region=region, city=city, **kwargs
    )
    return player


def force_privacy(player: Player, **changes: str) -> None:
    PlayerPrivacy.objects.filter(player=player).update(**changes)


# A search with no region, as it was before place search (criterion 8).


def test_a_missing_q_keeps_its_exact_error_body(viewer: Client) -> None:
    response = search(viewer)

    assert response.status_code == 422
    assert response.content == (
        b'{"code": "validation_error", "message": "The request is not valid.", '
        b'"errors": [{"field": "query.q", "code": "missing", '
        b'"message": "Field required"}]}'
    )


def test_a_search_with_no_region_answers_as_before(viewer: Client) -> None:
    # A player who hid their place, one who gave none, and a twentieth
    # result: a name search still finds them all, on one page.
    for number in range(21):
        living(f"Quillon Made{number:02d}")
    hidden = living("Quillon Aa")
    force_privacy(hidden, city_region_visibility=Visibility.PRIVATE)
    living("Quillon Ab", region="", city="")

    response = search(viewer, q="quillon", limit=20)

    assert names(response) == [
        "Quillon Aa",
        "Quillon Ab",
        *(f"Quillon Made{number:02d}" for number in range(18)),
    ]
    assert response.json()["has_more"] is None


def test_a_missing_q_comes_before_a_refused_limit(viewer: Client) -> None:
    assert errors(search(viewer, limit=0)) == [
        ("query.q", "missing"),
        ("query.limit", "greater_than_equal"),
    ]


# The query: which fields need which (criteria 1, 4, and 5).


def test_a_region_needs_no_q(viewer: Client) -> None:
    living("Sam Rivera")
    living("Ann Lee", region=OTHER_REGION)

    assert names(search(viewer, region=REGION)) == ["Sam Rivera"]


@pytest.mark.parametrize("params", [{}, {"region": REGION}])
@pytest.mark.parametrize(
    ("q", "code"), [("", "too_short"), ("  ab ", "too_short"), ("a" * 65, "too_long")]
)
def test_a_refused_q_is_refused_with_a_region_too(
    viewer: Client, params: dict[str, str], q: str, code: str
) -> None:
    assert errors(search(viewer, q=q, **params)) == [("query.q", code)]


def test_a_city_needs_a_region(viewer: Client) -> None:
    response = search(viewer, q="sam", city=CITY)

    assert errors(response) == [("query.city", "region_required")]
    assert CITY not in response.content.decode()


def test_an_offset_needs_a_region(viewer: Client) -> None:
    assert errors(search(viewer, q="sam", offset=1)) == [
        ("query.offset", "region_required")
    ]
    assert search(viewer, q="sam", offset=0).status_code == 200


@pytest.mark.parametrize(
    ("region", "code"),
    [("   ", "blank"), ("x" * 101, "too_long"), ("Zq\x00x", "invalid_characters")],
)
def test_a_refused_region_is_the_only_error(
    viewer: Client, region: str, code: str
) -> None:
    response = search(viewer, region=region, city=CITY, offset=10)

    assert errors(response) == [("query.region", code)]
    assert "Zq" not in response.content.decode()


@pytest.mark.parametrize(
    ("city", "code"),
    [("", "blank"), ("x" * 101, "too_long"), ("a\x00b", "invalid_characters")],
)
def test_a_refused_city_names_the_city(viewer: Client, city: str, code: str) -> None:
    assert errors(search(viewer, region=REGION, city=city)) == [("query.city", code)]


@pytest.mark.parametrize(
    ("limit", "offset"), [(20, 200), (1, 200), (10, 201), (10, 10**30)]
)
def test_an_offset_at_the_depth_or_past_it_is_refused(
    viewer: Client, limit: int, offset: int
) -> None:
    assert errors(search(viewer, region=REGION, limit=limit, offset=offset)) == [
        ("query.offset", "too_deep")
    ]


@pytest.mark.parametrize(("limit", "offset"), [(20, 181), (1, 199), (15, 195)])
def test_a_page_that_starts_within_the_depth_is_accepted(
    viewer: Client, limit: int, offset: int
) -> None:
    response = search(viewer, region=REGION, limit=limit, offset=offset)

    assert response.status_code == 200


def test_a_refused_limit_or_offset_names_its_own_field(viewer: Client) -> None:
    assert errors(search(viewer, region=REGION, limit=21, offset=185)) == [
        ("query.limit", "less_than_equal")
    ]
    assert errors(search(viewer, region=REGION, offset=-1)) == [
        ("query.offset", "greater_than_equal")
    ]


# Matching a place (criterion 2).


@pytest.mark.parametrize(
    ("params", "found"),
    [
        ({"region": REGION}, {"here", "next_town"}),
        ({"region": "  quillSHIRE "}, {"here", "next_town"}),
        ({"region": REGION, "city": CITY}, {"here"}),
        ({"region": REGION, "city": "  MARROWBY "}, {"here"}),
        ({"region": OTHER_REGION, "city": CITY}, {"same_city_name"}),
        ({"region": "Quill"}, set()),
        ({"region": REGION, "city": "Marrow"}, set()),
        ({"region": "%"}, set()),
        ({"region": "Quill%"}, set()),
        ({"region": "Quillshir_"}, set()),
        ({"region": REGION, "city": "%"}, set()),
        ({"region": "Elsewhere"}, set()),
    ],
)
def test_a_place_matches_exactly_as_the_rankings_match_it(
    viewer: Client, settings: Any, params: dict[str, str], found: set[str]
) -> None:
    settings.RANKING_AREA_MINIMUM = 1
    players = {
        "here": living("Sam Rivera"),
        "next_town": living("Ann Lee", city=OTHER_CITY),
        "same_city_name": living("Jo Moe", region=OTHER_REGION),
        "no_place": living("Kim Doe", region="", city=""),
    }
    for player in players.values():
        make_state(player, rating_format="singles", established=True)
    expected = {players[key].public_code for key in found}

    searched = search(viewer, **params).json()["items"]
    ranked = viewer.get(
        "/api/v1/rankings", {"rating_format": "singles", **params}
    ).json()["entries"]

    assert {item["code"] for item in searched} == expected
    assert {entry["code"] for entry in ranked} == expected


def test_a_name_and_a_place_must_both_match(viewer: Client) -> None:
    living("Sam Rivera")
    living("Ann Lee")
    living("Sam Rivas", region=OTHER_REGION)

    assert names(search(viewer, region=REGION, q="sam")) == ["Sam Rivera"]
    assert names(search(viewer, region=REGION, q="riv")) == ["Sam Rivera"]


# Who appears (criteria 3 and 4).


def _hide_place(player: Player) -> None:
    force_privacy(player, city_region_visibility=Visibility.PRIVATE)


def _leave_search(player: Player) -> None:
    force_privacy(player, search_visibility=Visibility.PRIVATE)


def _deactivate(player: Player) -> None:
    player.account.is_active = False
    player.account.save(update_fields=["is_active"])


def _remove_birth_year(player: Player) -> None:
    Player.objects.filter(pk=player.pk).update(birth_year=None)


def _remove_birth_month(player: Player) -> None:
    Player.objects.filter(pk=player.pk).update(birth_month=None)


def _remove_privacy_row(player: Player) -> None:
    PlayerPrivacy.objects.filter(player=player).delete()


@pytest.mark.parametrize(
    "leave_out",
    [
        _hide_place,
        _leave_search,
        _deactivate,
        _remove_birth_year,
        _remove_birth_month,
        _remove_privacy_row,
    ],
)
@pytest.mark.parametrize("params", [{}, {"q": "quillon"}, {"city": CITY}])
def test_a_player_left_out_never_appears(
    viewer: Client, leave_out: Any, params: dict[str, str]
) -> None:
    living("Quillon Shown")
    leave_out(living("Quillon Hidden"))

    assert names(search(viewer, region=REGION, **params)) == ["Quillon Shown"]


def test_a_player_aged_13_to_17_never_appears(viewer: Client) -> None:
    living("Quillon Teen", minor=True)

    assert names(search(viewer, region=REGION)) == []
    assert names(search(viewer, region=REGION, q="quillon")) == []


def test_the_viewers_own_hidden_place_does_not_match() -> None:
    own = living("Quillon Own")
    client = signed_in(own.account)
    assert names(search(client, region=REGION)) == ["Quillon Own"]

    _hide_place(own)

    assert names(search(client, region=REGION)) == []
    assert names(search(client, region=REGION, city=CITY, q="quillon")) == []
    # The name alone still finds them.
    assert names(search(client, q="quillon")) == ["Quillon Own"]


@pytest.mark.parametrize("own", [False, True], ids=["another_player", "own_player"])
@pytest.mark.parametrize(
    "params",
    [
        {"region": REGION},
        {"region": REGION, "city": CITY},
        {"region": REGION, "q": "quillon"},
        {"region": REGION, "limit": 2},
        {"region": REGION, "limit": 1, "offset": 1},
        {"region": REGION, "city": "x\x00"},
        {"region": REGION, "limit": 20, "offset": 190},
    ],
)
def test_the_answer_is_the_same_whatever_place_a_hidden_player_stored(
    params: dict[str, Any], own: bool
) -> None:
    living("Quillon Aa")
    living("Quillon Zz")
    # Sorts between the two, so it would take a place on a page.
    hidden = living("Quillon Mm")
    _hide_place(hidden)
    client = signed_in(hidden.account if own else UserFactory.create())

    answers = []
    for region, city in ((REGION, CITY), (OTHER_REGION, OTHER_CITY), ("", "")):
        Player.objects.filter(pk=hidden.pk).update(region=region, city=city)
        response = search(client, **params)
        answers.append((response.status_code, response.content))

    assert answers[0] == answers[1] == answers[2]


# Paging and order (criteria 5 and 6).


def test_pages_hold_every_player_once_in_order(viewer: Client) -> None:
    twins = sorted(living("Rivas Twin").public_code for _ in range(5))
    first = living("ann Lee").public_code
    last = living("Zed Moe").public_code

    pages = [
        search(viewer, region=REGION, limit=3, offset=offset).json()
        for offset in (0, 3, 6)
    ]

    codes = [item["code"] for page in pages for item in page["items"]]
    assert codes == [first, *twins, last]
    assert [page["has_more"] for page in pages] == [True, True, False]


def test_has_more_is_false_when_the_page_is_exactly_full(viewer: Client) -> None:
    living("Sam Rivera")
    living("Ann Lee")

    assert search(viewer, region=REGION, limit=2).json()["has_more"] is False
    assert search(viewer, region=REGION, limit=1).json()["has_more"] is True
    past_the_end = search(viewer, region=REGION, offset=5).json()
    assert past_the_end == {"items": [], "has_more": False}


def test_with_a_name_whole_name_matches_come_first(viewer: Client) -> None:
    for name in ("Sam Rivera", "ann rivers", "rivet Al", "Rivera Sam"):
        living(name)

    pages = [
        search(viewer, region=REGION, q="riv", limit=2, offset=offset)
        for offset in (0, 2)
    ]

    assert [names(page) for page in pages] == [
        ["Rivera Sam", "rivet Al"],
        ["ann rivers", "Sam Rivera"],
    ]


def test_nothing_is_said_to_follow_the_deepest_page(
    viewer: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("apps.players.api.SEARCH_DEPTH", 3)
    for number in range(5):
        living(f"Sam Made{number}")

    inside = search(viewer, region=REGION, limit=2).json()
    deepest = search(viewer, region=REGION, limit=2, offset=1).json()

    assert inside["has_more"] is True
    assert len(deepest["items"]) == 2
    assert deepest["has_more"] is False


# Queries (criterion 9).


def _queries(client: Client, **params: Any) -> list[str]:
    with CaptureQueriesContext(connection) as queries:
        assert search(client, **params).status_code == 200
    return [query["sql"] for query in queries]


@pytest.mark.parametrize("params", [{}, {"q": "quillon", "city": CITY}])
def test_the_query_count_does_not_grow_with_the_page(
    viewer: Client, params: dict[str, str]
) -> None:
    make_state(living("Quillon One"), rating_format="singles")
    one = len(_queries(viewer, region=REGION, limit=20, **params))
    for number in range(10):
        make_state(living(f"Quillon Made{number}"), rating_format="singles")

    assert len(_queries(viewer, region=REGION, limit=20, **params)) == one


def test_no_encrypted_value_is_loaded(viewer: Client) -> None:
    living("Quillon Adair")

    loaded = [
        sql.split(" FROM ")[0]
        for sql in _queries(viewer, region=REGION, city=CITY, q="quillon")
        if '"players_player"' in sql
    ]

    assert loaded
    for columns in loaded:
        for name in (
            "first_name",
            "last_name",
            "birth_year",
            "birth_month",
            "gender_division",
        ):
            assert f'"{name}"' not in columns


# The OpenAPI document.


def test_the_place_parameters_are_documented() -> None:
    document = Client().get("/api/v1/openapi.json").json()
    operation = document["paths"][SEARCH]["get"]

    parameters = {item["name"]: item for item in operation["parameters"]}
    assert list(parameters) == ["region", "city", "q", "limit", "offset"]
    assert not any(item["required"] for item in parameters.values())
    assert parameters["offset"]["schema"]["minimum"] == 0
    result = document["components"]["schemas"]["PlayerSearchOut"]
    assert set(result["required"]) == {"items", "has_more"}
