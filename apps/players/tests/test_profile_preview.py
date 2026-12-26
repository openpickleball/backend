"""A player previews their own profile as other players see it (issue #440).

Each of the eight player reads takes ``view_as=signed_in``. With the
caller's own Player's code, the answer (status and JSON) is exactly what
another signed-in, active Account that played none of the matches gets
for the same request without it, whatever the privacy settings, for a
player aged 13 to 17 too. With any other well-formed code (another
player's, an unknown one, or a caller with no Player) it is one fixed
422 on ``query.view_as``, decided before the code is looked up. Any
other value is ninja's 422 on the same field. Signed-out requests still
get 401. No Audit Event is recorded. Made-up data only.
"""

import json
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from typing import Any

import pytest
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import Client

from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditEvent
from apps.clubs.tests.factories import ClubFactory
from apps.matches.models import MatchFormat, MatchStatus, RatingFormat, Team
from apps.players.models import NameFormat, Player, PlayerPrivacy, Visibility
from apps.players.services import update_privacy
from apps.players.tests.factories import PlayerFactory
from apps.public_ids.codes import CodeType, generate
from apps.ratings.models import RatingChangeKind
from apps.ratings.tests.builders import saved_match
from apps.ratings.tests.factories import (
    make_history,
    make_match_update,
    make_replay,
    make_state,
)
from config.api import api

pytestmark = pytest.mark.django_db

PREVIEW = "view_as=signed_in"
NOT_OWN = {
    "code": "validation_error",
    "message": "The request is not valid.",
    "errors": [
        {
            "field": "query.view_as",
            "code": "not_own_player",
            "message": "You can only preview your own player.",
        }
    ],
}

# The eight reads, by operation id, as a path under /api/v1/players/{code}.
READS = {
    "get_player": "",
    "get_player_ratings": "/ratings",
    "get_player_peak_ratings": "/peak-ratings",
    "list_player_rating_history": "/rating-history",
    "get_player_stats": "/stats",
    "list_player_partner_stats": "/stats/partners",
    "get_player_head_to_head": "/stats/head-to-head/{opponent}",
    "list_player_matches": "/matches",
}

SIGNED_IN = Visibility.SIGNED_IN
PRIVATE = Visibility.PRIVATE
_SETTING_NAMES = (
    "city_region_visibility",
    "home_club_visibility",
    "gender_division_visibility",
    "age_group_visibility",
    "stats_visibility",
)
SETTINGS = {
    "all_signed_in": dict.fromkeys(_SETTING_NAMES, SIGNED_IN),
    "all_private": dict.fromkeys(_SETTING_NAMES, PRIVATE),
    "division_shown_stats_hidden": {
        "city_region_visibility": PRIVATE,
        "home_club_visibility": SIGNED_IN,
        "gender_division_visibility": SIGNED_IN,
        "age_group_visibility": PRIVATE,
        "stats_visibility": PRIVATE,
    },
    "division_hidden_stats_shown": {
        "city_region_visibility": SIGNED_IN,
        "home_club_visibility": PRIVATE,
        "gender_division_visibility": PRIVATE,
        "age_group_visibility": SIGNED_IN,
        "stats_visibility": SIGNED_IN,
    },
    # A player aged 13 to 17 keeps the defaults: every setting private.
    "minor": None,
}


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


def signed_in(account: Any) -> Client:
    client = Client()
    client.force_login(account)
    return client


@dataclass(frozen=True)
class World:
    owner: Player
    opponent: Player
    stranger: Any


def _set(player: Player, values: Mapping[str, str]) -> None:
    PlayerPrivacy.objects.filter(player=player).update(**values)


def _world(setting: str, *, opponent_stats: str = SIGNED_IN) -> World:
    """The owner with ratings in singles, doubles, and men's doubles,
    confirmed singles and doubles matches with live updates, a pending
    match, peaks from a replay of the two confirmed matches, a partner
    whose Account is inactive, and a stranger with a
    Player of their own who played none of the matches."""
    club = ClubFactory.create()
    minor = setting == "minor"
    owner: Player = PlayerFactory.create(minor=minor, gender_division="mens")
    Player.objects.filter(pk=owner.pk).update(home_club=club)
    opponent: Player = PlayerFactory.create(gender_division="mens")
    partner: Player = PlayerFactory.create(gender_division="mens")
    other: Player = PlayerFactory.create(gender_division="mens")
    for rating_format, rating in (
        (RatingFormat.SINGLES, 3.5),
        (RatingFormat.DOUBLES, 3.75),
        (RatingFormat.DOUBLES_MEN, 4.0),
    ):
        make_state(owner, rating_format=rating_format, rating=rating)
        make_state(opponent, rating_format=rating_format, rating=rating + 0.25)
        make_state(other, rating_format=rating_format, rating=rating - 0.25)
    singles, _ = saved_match(
        match_format=MatchFormat.SINGLES,
        players={Team.A: [owner], Team.B: [opponent]},
        games=((11, 6),),
    )
    doubles, _ = saved_match(
        players={Team.A: [owner, partner], Team.B: [opponent, other]},
    )
    saved_match(
        match_format=MatchFormat.SINGLES,
        players={Team.A: [owner], Team.B: [opponent]},
        games=((9, 11),),
        status=MatchStatus.PENDING,
        confirm=((Team.A, 0),),
    )
    make_history(owner, rating_format=RatingFormat.SINGLES)
    make_history(owner, rating_format=RatingFormat.DOUBLES_MEN)
    make_history(
        owner,
        kind=RatingChangeKind.LIVE_UPDATE,
        match=singles,
        rating_format=RatingFormat.SINGLES,
        delta=0.05,
    )
    make_history(
        owner,
        kind=RatingChangeKind.LIVE_UPDATE,
        match=doubles,
        rating_format=RatingFormat.DOUBLES_MEN,
        delta=0.04,
    )
    replay = make_replay()
    for match, rating_format, rating in (
        (singles, RatingFormat.SINGLES, 3.5),
        (doubles, RatingFormat.DOUBLES, 3.75),
        (doubles, RatingFormat.DOUBLES_MEN, 4.0),
    ):
        make_match_update(
            match, replay, {owner: (rating, 50.0)}, rating_format=rating_format
        )
    get_user_model().objects.filter(pk=partner.account_id).update(is_active=False)
    values = SETTINGS[setting]
    if values is not None:
        _set(owner, values)
    _set(opponent, {"stats_visibility": opponent_stats})
    stranger: Player = PlayerFactory.create()
    return World(owner=owner, opponent=opponent, stranger=stranger.account)


def _path(world: World, read: str, code: str | None = None) -> str:
    tail = READS[read].format(opponent=world.opponent.public_code)
    return f"/api/v1/players/{code or world.owner.public_code}{tail}"


def _answer(client: Client, path: str) -> tuple[int, Any]:
    response = client.get(path)
    return response.status_code, response.json()


def _preview(world: World, read: str) -> tuple[int, Any]:
    return _answer(signed_in(world.owner.account), f"{_path(world, read)}?{PREVIEW}")


def _stranger(world: World, read: str) -> tuple[int, Any]:
    return _answer(signed_in(world.stranger), _path(world, read))


def _own(world: World, read: str) -> tuple[int, Any]:
    return _answer(signed_in(world.owner.account), _path(world, read))


# The preview equals what another signed-in Account gets


@pytest.mark.parametrize("setting", list(SETTINGS))
@pytest.mark.parametrize("read", list(READS))
def test_the_preview_is_what_another_signed_in_account_gets(
    read: str, setting: str
) -> None:
    world = _world(setting)

    assert _preview(world, read) == _stranger(world, read)


@pytest.mark.parametrize("read", list(READS))
def test_the_preview_differs_from_the_players_own_view(read: str) -> None:
    # Some setup must hide something from others, or a preview that
    # ignored view_as would pass the equality test above.
    differs = []
    for setting in SETTINGS:
        world = _world(setting)
        differs.append(_preview(world, read) != _own(world, read))

    assert any(differs)


@pytest.mark.parametrize(
    ("owner_stats", "opponent_stats", "status"),
    [
        (SIGNED_IN, SIGNED_IN, 200),
        (PRIVATE, SIGNED_IN, 404),
        (SIGNED_IN, PRIVATE, 404),
    ],
)
def test_head_to_head_preview_follows_both_stats_settings(
    owner_stats: str, opponent_stats: str, status: int
) -> None:
    world = _world("all_signed_in", opponent_stats=opponent_stats)
    _set(world.owner, {"stats_visibility": owner_stats})

    preview = _preview(world, "get_player_head_to_head")

    assert preview == _stranger(world, "get_player_head_to_head")
    assert preview[0] == status
    assert _own(world, "get_player_head_to_head")[0] == 200


@pytest.mark.parametrize("read", list(READS))
def test_paging_parameters_still_apply_to_the_preview(read: str) -> None:
    world = _world("all_signed_in")
    query = "limit=1&offset=1"

    preview = _answer(
        signed_in(world.owner.account), f"{_path(world, read)}?{query}&{PREVIEW}"
    )

    assert preview == _answer(
        signed_in(world.stranger), f"{_path(world, read)}?{query}"
    )


@pytest.mark.parametrize("read", list(READS))
def test_without_view_as_the_owner_still_gets_their_own_view(read: str) -> None:
    world = _world("all_private")
    plain = _own(world, read)

    assert plain[0] == 200
    assert plain != _stranger(world, read)


@pytest.mark.parametrize("name_format", list(NameFormat))
@pytest.mark.parametrize(
    "read", ["get_player", "get_player_head_to_head", "list_player_matches"]
)
def test_the_preview_shows_the_name_others_see(read: str, name_format: str) -> None:
    world = _world("all_signed_in")
    update_privacy(
        player=world.owner,
        actor=world.owner.account,
        changes={"name_format": name_format},
    )

    assert _preview(world, read) == _stranger(world, read)


@pytest.mark.parametrize("read", list(READS))
def test_the_own_code_in_any_form_previews(read: str) -> None:
    world = _world("all_signed_in")
    loose = world.owner.public_code.replace("-", "").lower()

    preview = _answer(
        signed_in(world.owner.account), f"{_path(world, read, loose)}?{PREVIEW}"
    )

    assert preview[0] == 200
    assert preview == _stranger(world, read)


def test_head_to_head_with_the_own_code_twice_is_what_a_stranger_gets() -> None:
    world = _world("all_signed_in")
    code = world.owner.public_code
    path = f"/api/v1/players/{code}/stats/head-to-head/{code}"

    preview = _answer(signed_in(world.owner.account), f"{path}?{PREVIEW}")

    assert preview == _answer(signed_in(world.stranger), path)


# Refusals


@pytest.mark.parametrize("read", list(READS))
def test_a_malformed_code_is_the_same_404_with_view_as(read: str) -> None:
    world = _world("all_signed_in")
    client = signed_in(world.owner.account)
    path = _path(world, read, "xyz")

    plain = _answer(client, path)

    assert plain[0] == 404
    assert _answer(client, f"{path}?{PREVIEW}") == plain


@pytest.mark.parametrize("read", list(READS))
def test_an_empty_view_as_is_a_422_on_view_as(read: str) -> None:
    world = _world("all_signed_in")

    status, body = _answer(
        signed_in(world.owner.account), f"{_path(world, read)}?view_as="
    )

    assert status == 422
    assert [error["field"] for error in body["errors"]] == ["query.view_as"]


def _well_formed_unknown_code() -> str:
    taken = set(Player.objects.values_list("public_code", flat=True))
    while (code := generate(CodeType.PLAYER)) in taken:
        pass
    return code


@pytest.mark.parametrize("read", list(READS))
def test_another_players_code_gets_the_fixed_422(read: str) -> None:
    world = _world("all_signed_in")
    other = PlayerFactory.create()

    status, body = _answer(
        signed_in(world.owner.account),
        f"{_path(world, read, other.public_code)}?{PREVIEW}",
    )

    assert (status, body) == (422, NOT_OWN)


@pytest.mark.parametrize("read", list(READS))
def test_the_refusal_is_the_same_for_every_well_formed_code(read: str) -> None:
    world = _world("all_signed_in")
    unknown = _well_formed_unknown_code()
    no_player = UserFactory.create()

    answers = [
        _answer(
            signed_in(world.owner.account),
            f"{_path(world, read, world.opponent.public_code)}?{PREVIEW}",
        ),
        _answer(
            signed_in(world.owner.account), f"{_path(world, read, unknown)}?{PREVIEW}"
        ),
        _answer(signed_in(no_player), f"{_path(world, read)}?{PREVIEW}"),
    ]

    assert answers == [(422, NOT_OWN)] * 3


@pytest.mark.parametrize("read", list(READS))
def test_another_value_is_ninjas_422_on_view_as(read: str) -> None:
    world = _world("all_signed_in")

    status, body = _answer(
        signed_in(world.owner.account), f"{_path(world, read)}?view_as=bogus"
    )

    assert status == 422
    assert [error["field"] for error in body["errors"]] == ["query.view_as"]


@pytest.mark.parametrize("query", ["", f"?{PREVIEW}"])
@pytest.mark.parametrize("read", list(READS))
def test_signed_out_still_gets_401(read: str, query: str) -> None:
    world = _world("all_signed_in")

    response = Client().get(f"{_path(world, read)}{query}")

    assert response.status_code == 401


@pytest.mark.parametrize("read", list(READS))
def test_a_preview_records_no_audit_event(read: str) -> None:
    world = _world("all_signed_in")
    before = AuditEvent.objects.count()

    _preview(world, read)

    assert AuditEvent.objects.count() == before


# The OpenAPI document


def _operations() -> dict[str, dict[str, Any]]:
    document = json.loads(json.dumps(api.get_openapi_schema()))
    found = {}
    for methods in document["paths"].values():
        for operation in methods.values():
            if operation.get("operationId") in READS:
                found[operation["operationId"]] = operation
    return found


@pytest.mark.parametrize("read", list(READS))
def test_each_read_documents_view_as(read: str) -> None:
    operation = _operations()[read]

    (parameter,) = [p for p in operation["parameters"] if p["name"] == "view_as"]
    assert parameter["in"] == "query"
    assert parameter["required"] is False
    assert parameter["description"]
    assert "422" in operation["responses"]
