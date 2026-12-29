"""Joining a Club, the player's own Clubs, and a Club's member list through
the API (#884, ADR 0173). Made-up data only.
"""

import json
from collections.abc import Callable, Iterator
from typing import Any

import pytest
from allauth.account.models import EmailAddress
from django.core.cache import cache
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext

from apps.accounts.deletion import delete_account
from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.clubs.models import Club
from apps.clubs.tests.factories import ClubFactory, ClubRoleFactory, taken_down_club
from apps.matches.tests.factories import MatchParticipantFactory
from apps.players.club_api import ClubMembersThrottle
from apps.players.memberships import CLUB_LIMIT_MESSAGE, CLUB_MEMBERS_OFF_MESSAGE
from apps.players.models import ClubMembership, Player, PlayerPrivacy
from apps.players.tests.factories import PlayerFactory
from apps.public_ids.codes import CodeType, generate

pytestmark = pytest.mark.django_db

CLUBS = "/api/v1/clubs"
MY_CLUBS = "/api/v1/me/clubs"
ME_PLAYER = "/api/v1/me/player"


@pytest.fixture(autouse=True)
def _on(settings: Any) -> Iterator[None]:
    settings.CLUB_MEMBERS_ENABLED = True
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def player() -> Player:
    made: Player = PlayerFactory.create()
    return made


@pytest.fixture
def club() -> Club:
    made: Club = ClubFactory.create(name="Made-up Riverside Club")
    return made


def _send(account: User, method: str, path: str, body: object = None) -> Any:
    client = Client()
    client.force_login(account)
    kwargs: dict[str, Any] = {}
    if body is not None:
        kwargs = {"data": json.dumps(body), "content_type": "application/json"}
    return getattr(client, method)(path, **kwargs)


def _membership(club: Club | str) -> str:
    code = club if isinstance(club, str) else club.public_code
    return f"{CLUBS}/{code}/membership"


def _members(account: User, club: Club, **query: str | int) -> Any:
    client = Client()
    client.force_login(account)
    return client.get(f"{CLUBS}/{club.public_code}/members", query)


def _in(club: Club, *players: Player) -> None:
    for player in players:
        ClubMembership.objects.create(player=player, club=club)


def _named(name: str) -> Player:
    made: Player = PlayerFactory.create(display_name=name)
    return made


def _joined(player: Player) -> int:
    return ClubMembership.objects.filter(player=player).count()


# Joining


def test_a_player_joins_and_repeats_it(player: Player, club: Club) -> None:
    first = _send(player.account, "put", _membership(club))
    second = _send(player.account, "put", _membership(club))

    assert first.status_code == second.status_code == 200, first.content
    assert first.json() == second.json()
    assert first.json() == {
        "club": club.public_code,
        "name": club.name,
        "city": club.city,
        "region": club.region,
        "picture": None,
        "home_club": False,
    }
    assert _joined(player) == 1


def test_the_eleventh_join_gets_its_own_code(player: Player) -> None:
    clubs = ClubFactory.create_batch(11)
    _in(clubs[0], player)
    for club in clubs[1:10]:
        assert _send(player.account, "put", _membership(club)).status_code == 200

    refused = _send(player.account, "put", _membership(clubs[10]))

    assert refused.status_code == 409
    assert refused.json()["code"] == "club_limit"
    assert refused.json()["message"] == CLUB_LIMIT_MESSAGE
    # A repeat is safe at the limit too.
    assert _send(player.account, "put", _membership(clubs[0])).status_code == 200
    assert _joined(player) == 10


def test_a_club_that_cannot_be_joined_is_one_404(player: Player) -> None:
    down = taken_down_club()
    ClubRoleFactory.create(club=down, account=player.account)
    unknown = generate(CodeType.CLUB)

    answers = [
        _send(player.account, "put", _membership(code))
        for code in (down.public_code, unknown, "C-NOTACODE")
    ]

    assert [answer.status_code for answer in answers] == [404] * 3
    assert len({answer.content for answer in answers}) == 1
    assert _joined(player) == 0


def test_an_account_with_no_player_gets_404(club: Club) -> None:
    assert _send(UserFactory.create(), "put", _membership(club)).status_code == 404


def test_joining_while_off_is_one_403_before_any_lookup(
    player: Player, club: Club, settings: Any
) -> None:
    settings.CLUB_MEMBERS_ENABLED = False

    answers = [
        _send(player.account, "put", _membership(club)),
        _send(player.account, "put", _membership(generate(CodeType.CLUB))),
        _send(UserFactory.create(), "put", _membership(club)),
    ]

    assert [answer.status_code for answer in answers] == [403] * 3
    assert {answer.json()["message"] for answer in answers} == {
        CLUB_MEMBERS_OFF_MESSAGE
    }
    assert _joined(player) == 0


@pytest.mark.parametrize("method", ["put", "delete"])
def test_a_signed_out_request_gets_401(club: Club, method: str) -> None:
    assert getattr(Client(), method)(_membership(club)).status_code == 401
    assert Client().get(MY_CLUBS).status_code == 401
    assert Client().get(f"{CLUBS}/{club.public_code}/members").status_code == 401


# Leaving


@pytest.mark.parametrize("enabled", [True, False])
def test_leaving_always_gets_the_same_204(
    player: Player, club: Club, enabled: bool, settings: Any
) -> None:
    settings.CLUB_MEMBERS_ENABLED = enabled
    down = taken_down_club()
    _in(club, player)
    _in(down, player)
    codes = [club.public_code] * 2 + [down.public_code, generate(CodeType.CLUB)]

    answers = [_send(player.account, "delete", _membership(code)) for code in codes]
    answers.append(_send(UserFactory.create(), "delete", _membership(club)))

    assert [(a.status_code, a.content) for a in answers] == [(204, b"")] * 5
    assert _joined(player) == 0


def test_a_malformed_code_is_a_404_to_leave(player: Player) -> None:
    assert _send(player.account, "delete", _membership("C-NOPE")).status_code == 404


def test_leaving_the_home_club_clears_it(player: Player, club: Club) -> None:
    _send(player.account, "patch", ME_PLAYER, {"home_club": club.public_code})

    _send(player.account, "delete", _membership(club))

    assert _send(player.account, "get", ME_PLAYER).json()["home_club"] is None


# The home club at the limit


def test_a_home_club_past_the_limit_is_a_422_that_changes_nothing(
    player: Player, club: Club
) -> None:
    for other in ClubFactory.create_batch(10):
        _in(other, player)
    EmailAddress.objects.create(
        user=player.account, email=player.account.email, verified=True, primary=True
    )

    answers = [
        _send(
            player.account,
            "patch",
            ME_PLAYER,
            {
                "home_club": club.public_code,
                "city": "Elm",
                "privacy": {"stats_visibility": "private"},
            },
        ),
        _send(player.account, "post", ME_PLAYER, {"home_club": club.public_code}),
    ]

    for answer in answers:
        assert answer.status_code == 422
        assert answer.json()["errors"] == [
            {
                "field": "body.home_club",
                "code": "club_limit",
                "message": CLUB_LIMIT_MESSAGE,
            }
        ]
    stored = Player.objects.select_related("privacy").get(pk=player.pk)
    assert (stored.home_club_id, stored.city) == (None, player.city)
    assert stored.privacy.stats_visibility == "signed_in"
    assert _joined(player) == 10


# The player's own Clubs


@pytest.mark.parametrize("enabled", [True, False])
def test_my_clubs(player: Player, enabled: bool, settings: Any) -> None:
    settings.CLUB_MEMBERS_ENABLED = enabled
    alpha = ClubFactory.create(name="Alpha Courts")
    zulu = ClubFactory.create(name="Zulu Courts")
    down = taken_down_club()
    _in(alpha, player)
    _in(down, player)
    _send(player.account, "patch", ME_PLAYER, {"home_club": zulu.public_code})

    response = _send(player.account, "get", MY_CLUBS)

    assert response.status_code == 200
    assert [(row["club"], row["home_club"]) for row in response.json()] == [
        (zulu.public_code, True),
        (alpha.public_code, False),
    ]
    assert down.public_code not in response.content.decode()


def test_my_clubs_is_empty_with_no_player() -> None:
    response = _send(UserFactory.create(), "get", MY_CLUBS)

    assert (response.status_code, response.json()) == (200, [])


# The member list


def test_the_list_has_codes_and_names_only_in_name_order(club: Club) -> None:
    zed, amy, bob = _named("Zed Q."), _named("amy Q."), _named("Bob Q.")
    _in(club, zed, amy, bob)

    response = _members(UserFactory.create(), club)

    assert response.status_code == 200
    assert response.json() == {
        "items": [
            {"code": member.public_code, "display_name": member.display_name}
            for member in (amy, bob, zed)
        ],
        "count": 3,
    }


def test_pages_never_overlap_when_names_are_equal(club: Club) -> None:
    players = [_named("Sam Q.") for _ in range(5)]
    _in(club, *players)
    viewer = UserFactory.create()

    pages = [_members(viewer, club, limit=2, offset=n).json() for n in (0, 2, 4, 6)]

    assert [len(page["items"]) for page in pages] == [2, 2, 1, 0]
    assert [page["count"] for page in pages] == [5] * 4
    codes = [row["code"] for page in pages for row in page["items"]]
    assert codes == sorted(member.public_code for member in players)


@pytest.mark.parametrize(
    ("text", "found"),
    [
        ("rob", ["Robin Quill"]),
        ("QUI", ["Ana Quinn", "Robin Quill"]),
        ("mar", ["Ana Quinn-Marsh"]),
        ("inn", []),
        ("%%%", []),
    ],
)
def test_the_search_matches_as_player_search_does(
    club: Club, text: str, found: list[str]
) -> None:
    _in(club, _named("Robin Quill"))
    _named("Robin Elsewhere")
    if found == ["Ana Quinn-Marsh"]:
        _in(club, _named("Ana Quinn-Marsh"))
    else:
        _in(club, _named("Ana Quinn"))

    body = _members(UserFactory.create(), club, q=text).json()

    assert [row["display_name"] for row in body["items"]] == found
    assert body["count"] == len(found)


@pytest.mark.parametrize(
    "query",
    [
        {"q": "ab"},
        {"q": "x" * 65},
        {"q": "a\x00bc"},
        {"limit": 21},
        {"limit": 0},
        {"offset": -1},
        {"offset": 2**63},
    ],
)
def test_a_bad_query_is_a_422_without_the_value(
    club: Club, query: dict[str, str | int]
) -> None:
    response = _members(UserFactory.create(), club, **query)

    assert response.status_code == 422
    [(name, value)] = query.items()
    assert response.json()["errors"][0]["field"] == f"query.{name}"
    assert name != "q" or str(value) not in response.content.decode()


def test_the_list_while_off_is_one_403(
    player: Player, club: Club, settings: Any
) -> None:
    _in(club, player)
    settings.CLUB_MEMBERS_ENABLED = False
    unknown = Club(public_code=generate(CodeType.CLUB))

    answers = [_members(player.account, which) for which in (club, unknown)]

    assert [answer.status_code for answer in answers] == [403, 403]
    assert answers[0].json()["message"] == CLUB_MEMBERS_OFF_MESSAGE


def test_a_taken_down_clubs_list_is_for_its_own_admins(player: Player) -> None:
    down = taken_down_club()
    _in(down, player)
    admin = UserFactory.create()
    ClubRoleFactory.create(club=down, account=admin)

    assert _members(player.account, down).status_code == 404
    assert _members(admin, down).json()["count"] == 1


# The Club page


def test_the_page_counts_the_visible_members(player: Player, club: Club) -> None:
    hidden = PlayerFactory.create(minor=True)
    _in(club, player, hidden)

    def page(account: User) -> tuple[object, object]:
        body = _send(account, "get", f"{CLUBS}/{club.public_code}").json()
        return body["member_count"], body["is_member"]

    assert page(player.account) == (1, True)
    # Their own membership, though the list leaves them out.
    assert page(hidden.account) == (1, True)
    assert page(PlayerFactory.create().account) == (1, False)
    assert page(UserFactory.create()) == (1, False)


def test_the_page_has_no_count_while_off(
    player: Player, club: Club, settings: Any
) -> None:
    _in(club, player)
    settings.CLUB_MEMBERS_ENABLED = False

    body = _send(player.account, "get", f"{CLUBS}/{club.public_code}").json()

    assert (body["member_count"], body["is_member"]) == (None, True)


def test_no_other_club_answer_has_the_count(club: Club) -> None:
    admin = UserFactory.create()
    ClubRoleFactory.create(club=club, account=admin)

    [listed] = _send(admin, "get", CLUBS).json()

    assert not {"member_count", "is_member"} & set(listed)


# Nobody learns that a member was left out


def _club_private() -> Player:
    player = _named("Hidden Quill")
    # By the name an app that was not updated sends.
    response = _send(
        player.account,
        "patch",
        ME_PLAYER,
        {"privacy": {"home_club_visibility": "private"}},
    )
    assert response.status_code == 200
    return player


def _search_private() -> Player:
    player = _named("Hidden Quill")
    PlayerPrivacy.objects.filter(player=player).update(search_visibility="private")
    return player


def _minor() -> Player:
    made: Player = PlayerFactory.create(minor=True, display_name="Hidden Quill")
    return made


def _inactive() -> Player:
    player = _named("Hidden Quill")
    User.objects.filter(pk=player.account_id).update(is_active=False)
    return player


def _no_privacy_row() -> Player:
    player = _named("Hidden Quill")
    PlayerPrivacy.objects.filter(player=player).delete()
    return player


def _deleted() -> Player:
    player = _named("Hidden Quill")
    MatchParticipantFactory.create(player=player)
    return player


@pytest.mark.parametrize(
    "make",
    [_club_private, _search_private, _minor, _inactive, _no_privacy_row, _deleted],
)
@pytest.mark.parametrize("as_admin", [True, False])
def test_a_hidden_member_leaves_no_trace(
    make: Callable[[], Player], as_admin: bool
) -> None:
    same = {"name": "Made-up Twin Club", "city": "Elm", "region": "NR"}
    joined, never_joined = ClubFactory.create_batch(2, **same)
    shown = [_named("Hidden Quilter"), _named("Zoe Q.")]
    _in(joined, *shown)
    _in(never_joined, *shown)
    hidden = make()
    _in(joined, hidden)
    if make is _deleted:
        delete_account(hidden.account, actor=hidden.account)
    viewer = UserFactory.create()
    if as_admin:
        for club in (joined, never_joined):
            ClubRoleFactory.create(club=club, account=viewer)

    def answers(club: Club) -> list[bytes]:
        found = [
            _send(viewer, "get", f"{CLUBS}/{club.public_code}"),
            _members(viewer, club),
            _members(viewer, club, limit=1, offset=1),
            _members(viewer, club, q="Hidden Qui"),
        ]
        assert [answer.status_code for answer in found] == [200] * 4
        code = str(club.public_code).encode()
        return [answer.content.replace(code, b"CODE") for answer in found]

    assert answers(joined) == answers(never_joined)
    assert b'"count": 2' in answers(joined)[1]


@pytest.mark.parametrize("make", [_club_private, _search_private, _minor])
def test_a_hidden_member_does_not_see_themselves_either(
    make: Callable[[], Player], club: Club
) -> None:
    hidden = make()
    _in(club, hidden)

    assert _members(hidden.account, club).json() == {"items": [], "count": 0}


# Queries


def test_the_queries_do_not_grow_with_the_members(club: Club) -> None:
    viewer = PlayerFactory.create().account

    def queries(path: str) -> list[str]:
        client = Client()
        client.force_login(viewer)
        client.get(path)
        with CaptureQueriesContext(connection) as captured:
            assert client.get(path).status_code == 200
        return [query["sql"] for query in captured.captured_queries]

    _in(club, PlayerFactory.create())
    paths = [
        f"{CLUBS}/{club.public_code}",
        f"{CLUBS}/{club.public_code}/members",
        MY_CLUBS,
    ]
    few = [len(queries(path)) for path in paths]
    _in(club, *[PlayerFactory.create() for _ in range(6)])
    for other in ClubFactory.create_batch(4):
        _in(other, viewer.player)

    assert [len(queries(path)) for path in paths] == few
    # No encrypted column is read.
    listed = " ".join(queries(paths[1]))
    for column in ("first_name", "last_name", "birth_year", "gender_division"):
        assert f'"players_player"."{column}"' not in listed


# The throttle


def test_the_list_and_its_search_share_a_minute_limit(
    club: Club, monkeypatch: pytest.MonkeyPatch
) -> None:
    # On a minute boundary, so no window ends during the test.
    monkeypatch.setattr(
        ClubMembersThrottle, "timer", staticmethod(lambda: 1_800_000_000.0)
    )
    viewer = UserFactory.create()
    for _ in range(15):
        assert _members(viewer, club).status_code == 200
        assert _members(viewer, club, q="made").status_code == 200

    refused = _members(viewer, club)

    assert refused.status_code == 429
    assert int(refused["Retry-After"]) > 0
    # Player search and the Club page have their own budgets.
    assert _send(viewer, "get", "/api/v1/players/search?q=made").status_code == 200
    assert _send(viewer, "get", f"{CLUBS}/{club.public_code}").status_code == 200
    assert _members(UserFactory.create(), club).status_code == 200
