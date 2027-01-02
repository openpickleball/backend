"""A Club's ranking at /api/v1/clubs/{code}/rankings (#886, ADR 0175).

It lists the members of one Club that a ranking may list and that the
Club's member list shows, best first, as ``list_rankings`` does. Nothing in
an answer says that a member was left out. Made-up data only.
"""

import itertools
import json
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import date
from typing import Any

import pytest
from django.core.cache import cache
from django.db import connection
from django.test import Client, override_settings
from django.test.utils import CaptureQueriesContext

from apps.accounts.deletion import delete_account
from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.clubs.models import Club
from apps.clubs.tests.factories import ClubFactory, ClubRoleFactory, taken_down_club
from apps.matches.models import RatingFormat
from apps.matches.tests.factories import MatchParticipantFactory
from apps.players import club_api
from apps.players.models import ClubMembership, Player, PlayerPrivacy
from apps.players.tests.factories import PlayerFactory
from apps.public_ids.codes import CodeType, generate
from apps.ratings.tests.factories import make_replay, make_state
from config.throttling import FixedWindowThrottle

pytestmark = pytest.mark.django_db

CLUBS = "/api/v1/clubs"
RANKINGS = "/api/v1/rankings"
ME_PLAYER = "/api/v1/me/player"
THROTTLED = {"code": "throttled", "message": "Too many requests.", "errors": []}
# Half a minute into a minute, and hours into a day.
PINNED_NOW = float(20_833 * 86_400 + 8 * 3_600 + 30)


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def viewer() -> Client:
    return signed_in(UserFactory.create())


@pytest.fixture
def club() -> Club:
    made: Club = ClubFactory.create()
    return made


def signed_in(account: User) -> Client:
    client = Client()
    client.force_login(account)
    return client


def join(club: Club, *players: Player) -> None:
    for player in players:
        ClubMembership.objects.create(player=player, club=club)


def ranked(
    rating: float,
    *clubs: Club,
    reliability: float = 70.0,
    rating_format: str = RatingFormat.DOUBLES,
    established: bool = True,
    **player: Any,
) -> Player:
    """An adult member of ``clubs`` with one rating."""
    made: Player = PlayerFactory.create(**player)
    make_state(
        made,
        rating_format=rating_format,
        rating=rating,
        reliability=reliability,
        established=established,
    )
    for club in clubs:
        join(club, made)
    return made


def path(club: Club | str) -> str:
    code = club if isinstance(club, str) else club.public_code
    return f"{CLUBS}/{code}/rankings"


def get(client: Client, club: Club | str, **params: Any) -> Any:
    params.setdefault("rating_format", "doubles")
    return client.get(path(club), params)


def members(client: Client, club: Club) -> Any:
    return client.get(f"{CLUBS}/{club.public_code}/members")


def codes(response: Any) -> list[str]:
    assert response.status_code == 200, response.json()
    return [entry["code"] for entry in response.json()["entries"]]


def change_own_settings(player: Player, **settings: str) -> None:
    response = signed_in(player.account).patch(
        ME_PLAYER,
        data=json.dumps({"privacy": settings}),
        content_type="application/json",
    )
    assert response.status_code == 200, response.json()


# Sign-in and the answer's shape


def test_sign_in_is_required(club: Club) -> None:
    assert Client().get(path(club), {"rating_format": "doubles"}).status_code == 401


def test_the_whole_answer(viewer: Client, club: Club) -> None:
    make_replay(as_of=date(2026, 4, 1))
    player = ranked(4.25, club, reliability=81.5)

    response = get(viewer, club)

    assert response.status_code == 200
    assert "no-store" in response["Cache-Control"]
    assert response.json() == {
        "rating_format": "doubles",
        "demonstration": True,
        "as_of": "2026-04-01",
        "has_more": False,
        "entries": [
            {
                "rank": 1,
                "code": player.public_code,
                "display_name": player.display_name,
                "rating": 4.25,
                "reliability": 81.5,
                "reliability_level": "reliable",
                "established": True,
                "provisional": True,
                "demonstration": True,
            }
        ],
    }


def test_equal_ratings_share_a_rank(viewer: Client, club: Club) -> None:
    low = ranked(3.0, club)
    less_reliable = ranked(4.0, club, reliability=60.0)
    more_reliable = ranked(4.0, club, reliability=90.0)
    top = ranked(5.0, club)

    response = get(viewer, club)

    assert codes(response) == [
        player.public_code for player in (top, more_reliable, less_reliable, low)
    ]
    assert [entry["rank"] for entry in response.json()["entries"]] == [1, 2, 2, 4]


def test_a_club_of_every_ranked_player_ranks_them_as_everyone_is(
    viewer: Client, club: Club
) -> None:
    for rating, reliability in ((3.0, 70.0), (4.0, 61.0), (4.0, 75.0), (5.0, 80.0)):
        ranked(rating, club, reliability=reliability)

    pages: list[dict[str, Any]] = [{}, {"limit": 2, "offset": 1}]
    for page in pages:
        mine = get(viewer, club, **page).json()
        everyone = viewer.get(RANKINGS, {"rating_format": "doubles", **page}).json()

        assert mine["entries"]
        assert mine["entries"] == everyone["entries"]
        assert mine["has_more"] == everyone["has_more"]


# The rating format


@pytest.mark.parametrize("rating_format", ["singles", "doubles"])
def test_both_official_ratings_are_offered(
    viewer: Client, club: Club, rating_format: str
) -> None:
    ranked(
        5.0, club, rating_format={"singles": "doubles"}.get(rating_format, "singles")
    )
    player = ranked(4.0, club, rating_format=rating_format)

    response = get(viewer, club, rating_format=rating_format)

    assert codes(response) == [player.public_code]
    assert response.json()["rating_format"] == rating_format


@pytest.mark.parametrize(
    "rating_format",
    ["mixed_doubles", "doubles_men", "doubles_women", "doubles_seniors"],
)
def test_no_other_format_has_a_ranking(
    viewer: Client, club: Club, rating_format: str
) -> None:
    response = get(viewer, club, rating_format=rating_format)

    assert response.status_code == 422
    [error] = response.json()["errors"]
    assert (error["field"], error["code"]) == ("query.rating_format", "invalid_choice")


def test_the_rating_format_is_required(viewer: Client, club: Club) -> None:
    assert viewer.get(path(club)).status_code == 422


def test_a_category_stat_is_never_ranked(viewer: Client, club: Club) -> None:
    player = ranked(4.0, club)
    make_state(player, rating_format=RatingFormat.MIXED_DOUBLES, rating=5.5)
    ranked(5.0, club, rating_format=RatingFormat.MIXED_DOUBLES)

    [entry] = get(viewer, club).json()["entries"]

    assert (entry["code"], entry["rating"]) == (player.public_code, 4.0)


# Pages


def test_pages_never_overlap(viewer: Client, club: Club) -> None:
    players = [ranked(4.0, club) for _ in range(5)]

    pages = [get(viewer, club, limit=2, offset=offset) for offset in (0, 2, 4)]

    assert [code for page in pages for code in codes(page)] == sorted(
        player.public_code for player in players
    )
    assert [page.json()["has_more"] for page in pages] == [True, True, False]


@pytest.mark.parametrize(
    ("page", "name", "code"),
    [
        ({"limit": 26}, "limit", "too_large"),
        ({"limit": 0}, "limit", None),
        ({"offset": -1}, "offset", None),
        ({"offset": 76}, "offset", "too_deep"),
        ({"offset": 91, "limit": 10}, "offset", "too_deep"),
    ],
)
def test_page_limits_are_refused(
    viewer: Client, club: Club, page: dict[str, int], name: str, code: str | None
) -> None:
    response = get(viewer, club, **page)

    assert response.status_code == 422
    [error] = response.json()["errors"]
    assert error["field"] == f"query.{name}"
    assert code is None or error["code"] == code


@override_settings(RANKING_PAGE_SIZE=2, RANKING_DEPTH=2)
def test_only_listed_members_use_up_the_depth(viewer: Client, club: Club) -> None:
    ranked(5.9)
    ranked(5.8, ClubFactory.create())
    for setting in ("club_visibility", "search_visibility", "ranking_visibility"):
        change_own_settings(ranked(5.7, club), **{setting: "private"})
    first, second = ranked(4.0, club), ranked(3.0, club)
    ranked(2.5, club)

    response = get(viewer, club)

    assert codes(response) == [first.public_code, second.public_code]
    assert [entry["rank"] for entry in response.json()["entries"]] == [1, 2]
    assert response.json()["has_more"] is False


# Nobody learns that a member was left out


@dataclass(frozen=True)
class Hidden:
    """How a player is made, and what then keeps them out."""

    hide: Callable[[Player], object] = lambda player: None
    ranked: dict[str, Any] = field(default_factory=dict)


def _setting(name: str) -> Callable[[Player], object]:
    return lambda player: change_own_settings(player, **{name: "private"})


def _delete(player: Player) -> None:
    # A Player in a match is kept after Account deletion.
    MatchParticipantFactory.create(player=player)
    delete_account(player.account, actor=player.account)


def _store(**settings: str) -> Callable[[Player], object]:
    return lambda player: PlayerPrivacy.objects.filter(player=player).update(**settings)


def _leave(player: Player) -> None:
    [membership] = ClubMembership.objects.filter(player=player).select_related("club")
    response = signed_in(player.account).delete(
        f"{CLUBS}/{membership.club.public_code}/membership"
    )
    assert response.status_code == 204


HIDDEN = {
    "club_private": Hidden(_setting("club_visibility")),
    "search_private": Hidden(_setting("search_visibility")),
    "ranking_private": Hidden(_setting("ranking_visibility")),
    "minor": Hidden(ranked={"minor": True}),
    # A release before Club members let them show their home club.
    "minor_showing_clubs": Hidden(
        _store(club_visibility="signed_in"), ranked={"minor": True}
    ),
    "inactive": Hidden(
        lambda player: User.objects.filter(pk=player.account_id).update(is_active=False)
    ),
    "no_privacy_row": Hidden(
        lambda player: PlayerPrivacy.objects.filter(player=player).delete()
    ),
    "deleted": Hidden(_delete),
    "not_established": Hidden(ranked={"established": False}),
    "left_the_club": Hidden(_leave),
    "never_joined": Hidden(
        lambda player: ClubMembership.objects.filter(player=player).delete()
    ),
}


@pytest.mark.parametrize("case", HIDDEN.values(), ids=HIDDEN.keys())
@pytest.mark.parametrize("as_admin", [True, False])
def test_a_hidden_player_leaves_no_trace(case: Hidden, as_admin: bool) -> None:
    joined, never_joined = ClubFactory.create_batch(2)
    shown = [ranked(rating, joined, never_joined).public_code for rating in (4.0, 3.5)]
    # Rated highest, so a gap in the ranks or in a page would show.
    case.hide(ranked(5.5, joined, **case.ranked))
    account = UserFactory.create()
    if as_admin:
        for club in (joined, never_joined):
            ClubRoleFactory.create(club=club, account=account)
    viewer = signed_in(account)

    def answers(club: Club) -> list[bytes]:
        found = [
            get(viewer, club),
            get(viewer, club, limit=1),
            get(viewer, club, limit=2),
        ]
        assert [answer.status_code for answer in found] == [200] * 3
        return [answer.content for answer in found]

    assert answers(joined) == answers(never_joined)
    assert codes(get(viewer, joined)) == shown


def test_a_member_nothing_hides_is_listed(viewer: Client, club: Club) -> None:
    """The control for the test above: the same player, not hidden."""
    ranked(4.0, club)
    top = ranked(5.5, club)

    assert codes(get(viewer, club))[0] == top.public_code


@pytest.mark.parametrize(
    "name",
    [
        "club_private",
        "search_private",
        "ranking_private",
        "minor",
        "minor_showing_clubs",
        "not_established",
    ],
)
def test_a_hidden_player_gets_the_same_answer_as_anyone(
    viewer: Client, club: Club, name: str
) -> None:
    ranked(4.0, club)
    player = ranked(5.5, club, **HIDDEN[name].ranked)
    HIDDEN[name].hide(player)

    own = get(signed_in(player.account), club)

    assert own.status_code == 200
    assert own.content == get(viewer, club).content
    assert player.public_code not in codes(own)


def test_the_area_and_city_settings_do_not_matter(viewer: Client, club: Club) -> None:
    player = ranked(4.0, club, city="Testville", region="Made-up Region")
    change_own_settings(
        player, area_ranking_visibility="private", city_region_visibility="private"
    )

    response = get(viewer, club)

    assert codes(response) == [player.public_code]
    assert "Testville" not in response.content.decode()


def test_nobody_is_ranked_and_missing_from_the_member_list(
    viewer: Client, club: Club
) -> None:
    names = ("club_visibility", "search_visibility", "ranking_visibility")
    listed, in_ranking = set(), set()
    for number, values in enumerate(
        itertools.product(("signed_in", "private"), repeat=3)
    ):
        player = ranked(3.0 + number / 10, club)
        settings = dict(zip(names, values, strict=True))
        _store(**settings)(player)
        if (values[0], values[1]) == ("signed_in", "signed_in"):
            listed.add(player.public_code)
            if values[2] == "signed_in":
                in_ranking.add(player.public_code)

    ranking = set(codes(get(viewer, club)))
    member_list = {row["code"] for row in members(viewer, club).json()["items"]}

    assert ranking <= member_list
    assert (len(in_ranking), len(listed)) == (1, 2)
    assert (ranking, member_list) == (in_ranking, listed)


def test_a_club_with_nobody_to_rank_says_nothing_about_hidden_members(
    viewer: Client, club: Club
) -> None:
    for name in ("ranking_private", "minor", "not_established"):
        case = HIDDEN[name]
        case.hide(ranked(4.0, club, **case.ranked))

    empty = get(viewer, ClubFactory.create())

    assert empty.status_code == 200
    assert empty.json() == {
        "rating_format": "doubles",
        "demonstration": True,
        "as_of": None,
        "has_more": False,
        "entries": [],
    }
    assert get(viewer, club).content == empty.content


# The next request


@pytest.mark.parametrize(
    "setting", ["club_visibility", "search_visibility", "ranking_visibility"]
)
def test_a_setting_counts_from_the_next_request(
    viewer: Client, club: Club, setting: str
) -> None:
    player = ranked(4.0, club)
    assert codes(get(viewer, club)) == [player.public_code]

    change_own_settings(player, **{setting: "private"})
    assert codes(get(viewer, club)) == []

    change_own_settings(player, **{setting: "signed_in"})
    assert codes(get(viewer, club)) == [player.public_code]


@pytest.mark.parametrize("name", ["left_the_club", "inactive"])
def test_leaving_and_deactivation_count_from_the_next_request(
    viewer: Client, club: Club, name: str
) -> None:
    player = ranked(4.0, club)
    assert codes(get(viewer, club)) == [player.public_code]

    HIDDEN[name].hide(player)

    assert codes(get(viewer, club)) == []


# Which Clubs


def test_a_club_that_is_not_shown_is_one_404(viewer: Client) -> None:
    down = taken_down_club()
    ranked(4.0, down)

    answers = [
        get(viewer, code)
        for code in (down.public_code, generate(CodeType.CLUB), "C-NOTACODE")
    ]

    assert [answer.status_code for answer in answers] == [404] * 3
    assert len({answer.content for answer in answers}) == 1


def test_a_taken_down_clubs_ranking_is_for_its_own_admins(viewer: Client) -> None:
    down = taken_down_club()
    player = ranked(4.0, down)
    admin = UserFactory.create()
    ClubRoleFactory.create(club=down, account=admin)

    assert get(signed_in(player.account), down).status_code == 404
    assert codes(get(signed_in(admin), down)) == [player.public_code]

    Club.objects.filter(pk=down.pk).update(taken_down_at=None)
    assert codes(get(viewer, down)) == [player.public_code]


# Queries


def test_the_queries_do_not_grow_with_the_members(viewer: Client, club: Club) -> None:
    def queries() -> list[str]:
        with CaptureQueriesContext(connection) as captured:
            assert get(viewer, club).status_code == 200
        return [query["sql"] for query in captured.captured_queries]

    ranked(4.0, club)
    queries()
    few = queries()
    for _ in range(10):
        ranked(4.0, club)
    many = queries()

    assert len(many) == len(few)
    [ranking] = [sql for sql in many if "ratings_ratingstate" in sql]
    # No encrypted column is read. Only whether a birth year and month are set.
    assert not re.search(r'"(first_name|last_name|gender_division)"', ranking)
    assert not re.search(r'"birth_(year|month)"(?! IS NOT NULL)', ranking)


# The throttle


def test_the_ranking_and_the_member_list_share_a_minute_limit(
    viewer: Client, club: Club, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(FixedWindowThrottle, "timer", staticmethod(lambda: PINNED_NOW))
    for _ in range(15):
        assert get(viewer, club).status_code == 200
        assert members(viewer, club).status_code == 200

    refused = [get(viewer, club), members(viewer, club)]

    for answer in refused:
        assert answer.status_code == 429
        assert answer.json() == THROTTLED
        assert int(answer["Retry-After"]) == 30
    # The ranking of everyone and the Account have their own budgets.
    assert viewer.get(RANKINGS, {"rating_format": "doubles"}).status_code == 200
    assert viewer.get("/api/v1/accounts/me").status_code == 200
    assert get(signed_in(UserFactory.create()), club).status_code == 200


def test_the_ranking_and_the_member_list_share_a_day_limit(
    viewer: Client, club: Club, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(club_api, "SEARCH_DAY_LIMIT", 3)
    now = [PINNED_NOW]
    monkeypatch.setattr(FixedWindowThrottle, "timer", staticmethod(lambda: now[0]))

    statuses = []
    for ask in (get, members, get, members, get):
        statuses.append(ask(viewer, club).status_code)
        now[0] += 60

    assert statuses == [200, 200, 200, 429, 429]


@override_settings(API_RANKING_THROTTLE_PER_MINUTE=1)
def test_the_ranking_of_everyone_does_not_spend_a_clubs_budget(
    viewer: Client, club: Club, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(FixedWindowThrottle, "timer", staticmethod(lambda: PINNED_NOW))
    asked = [viewer.get(RANKINGS, {"rating_format": "doubles"}) for _ in range(2)]

    assert [answer.status_code for answer in asked] == [200, 429]
    assert [get(viewer, club).status_code for _ in range(2)] == [200, 200]
