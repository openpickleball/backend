"""An AI assistant reads exactly what its player reads in the app (issue
#946, ADR 0159, section 4): the same status and the same body, whoever the
player asks about and whatever that player shows. Made-up data only.
"""

from typing import Any

import pytest
from django.contrib.auth import get_user_model
from django.core.cache import cache

from apps.clubs.tests.factories import ClubFactory
from apps.partners.tests.assistant_reads import (
    PATHS,
    V1,
    api_token,
    read,
    signed_in,
)
from apps.players.models import ClubMembership, PlayerPrivacy, Visibility
from apps.players.tests.test_profile_preview import SETTINGS, World, _world
from apps.public_ids.codes import CodeType, generate

pytestmark = pytest.mark.django_db

# The listed operations about one player, whose answers depend on who asks.
ABOUT_A_PLAYER = [name for name, path in PATHS.items() if "{code}" in path]


@pytest.fixture(autouse=True)
def _clear_cache() -> Any:
    cache.clear()
    yield
    cache.clear()


def _answer(response: Any) -> tuple[int, Any, str | None]:
    return response.status_code, response.json(), response.get("Cache-Control")


def _both(account: Any, path: str) -> tuple[int, Any]:
    """The one answer of ``path`` by session and by token. The cache of the
    ratings is emptied between them, so neither reads the other's."""
    by_session = _answer(signed_in(account).get(path))
    cache.clear()
    by_token = _answer(read(path, api_token(account)))
    assert by_token == by_session
    assert "public" not in (by_token[2] or "")
    return by_token[:2]


def _path(world: World, operation: str, code: str | None = None) -> str:
    return PATHS[operation].format(code=code or world.owner.public_code)


@pytest.mark.parametrize("setting", list(SETTINGS))
@pytest.mark.parametrize("operation", ABOUT_A_PLAYER)
def test_the_answer_about_a_player_is_the_apps(operation: str, setting: str) -> None:
    world = _world(setting)
    path = _path(world, operation)

    own = _both(world.owner.account, path)
    preview = _both(world.owner.account, f"{path}?view_as=signed_in")
    others = _both(world.stranger, path)

    assert own[0] == others[0] == 200
    assert preview == others
    if setting in ("all_private", "minor"):
        # Something is hidden, or the test would compare nothing.
        assert own != others


def test_a_division_that_is_hidden_stays_hidden() -> None:
    """The doubles categories name the player's gender division."""
    world = _world("division_hidden_stats_shown")
    raw = api_token(world.stranger)

    ratings = read(_path(world, "get_player_ratings"), raw).json()["ratings"]
    history = read(_path(world, "list_player_rating_history"), raw).json()["items"]
    profile = read(_path(world, "get_player"), raw).json()

    assert set(ratings) == {"singles", "doubles"}
    assert {item["rating_format"] for item in history} <= {"singles", "doubles"}
    assert profile["gender_division"] is None
    own = read(_path(world, "get_player_ratings"), api_token(world.owner.account))
    assert "doubles_men" in own.json()["ratings"]


def test_the_ratings_cache_never_mixes_two_players() -> None:
    world = _world("all_private")
    path = _path(world, "get_player_ratings")
    own, other = api_token(world.owner.account), api_token(world.stranger)

    first = read(path, own).json()
    second = read(path, other).json()

    assert set(first["ratings"]) - set(second["ratings"]) == {"doubles_men"}
    assert signed_in(world.stranger).get(path).json() == second
    assert signed_in(world.owner.account).get(path).json() == first


@pytest.mark.parametrize("operation", ABOUT_A_PLAYER)
def test_what_is_not_found_or_not_valid_is_the_apps(operation: str) -> None:
    world = _world("all_signed_in")
    get_user_model().objects.filter(pk=world.opponent.account_id).update(
        is_active=False
    )

    def status(path: str) -> int:
        return _both(world.stranger, path)[0]

    assert status(_path(world, operation, world.opponent.public_code)) == 404
    assert status(_path(world, operation, generate(CodeType.PLAYER))) == 404
    assert status(_path(world, operation, "made-up")) == 404
    assert status(f"{_path(world, operation)}?view_as=signed_in") == 422
    assert status(f"{_path(world, operation)}?view_as=made-up") == 422


@pytest.mark.parametrize(
    "query",
    ["limit=1", "limit=1&offset=1", "limit=0", "limit=101", "offset=-1", "limit=x"],
)
@pytest.mark.parametrize(
    "operation", ["list_player_matches", "list_player_rating_history"]
)
def test_pages_are_the_apps(operation: str, query: str) -> None:
    world = _world("all_signed_in")

    _both(world.stranger, f"{_path(world, operation)}?{query}")


@pytest.mark.parametrize("viewer", ["owner", "stranger"])
@pytest.mark.parametrize("setting", list(SETTINGS))
def test_search_is_the_apps(setting: str, viewer: str) -> None:
    world = _world(setting)
    account = world.stranger if viewer == "stranger" else world.owner.account
    world.owner.city, world.owner.region = "Made-up Falls", "Quillshire"
    world.owner.save(update_fields=["city", "region"])
    PlayerPrivacy.objects.filter(player=world.owner).update(
        search_visibility=Visibility.SIGNED_IN
    )
    name = world.owner.display_name[:3]

    status, found = _both(account, f"{V1}/players/search?q={name}&limit=20")
    assert status == 200
    shown = [item["code"] for item in found["items"]]
    assert world.owner.public_code in shown

    for query, expected in (
        ("region=Quillshire", 200),
        ("region=Quillshire&city=Made-up+Falls&limit=1", 200),
        ("region=Quillshire&offset=200", 422),
        ("q=a", 422),
        ("", 422),
    ):
        assert _both(account, f"{V1}/players/search?{query}")[0] == expected


def test_my_clubs_and_my_code_are_the_apps() -> None:
    world = _world("all_private")
    account = world.owner.account
    assert _both(account, PATHS["list_my_memberships"]) == (200, [])
    club = ClubFactory.create()
    ClubMembership.objects.create(player=world.owner, club=club)
    ClubMembership.objects.create(player=world.opponent, club=ClubFactory.create())

    status, clubs = _both(account, PATHS["list_my_memberships"])
    code = _both(account, PATHS["get_my_player_code"])

    assert (status, [item["club"] for item in clubs]) == (200, [club.public_code])
    assert code[1]["player"] == world.owner.public_code
