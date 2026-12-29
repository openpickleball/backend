"""A Club's matches at /api/v1/clubs/{code}/matches (#887, ADR 0176).

It lists the matches that name one Club, newest first, and only those where
every player shows their Clubs and is known to be 18 or older. Nothing in an
answer says that a match was left out. Made-up data only.
"""

import json
import re
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from django.core.cache import cache
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.accounts.deletion import delete_account
from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.clubs.models import Club
from apps.clubs.tests.factories import (
    ClubFactory,
    ClubOrganizerGrantFactory,
    ClubRoleFactory,
    OrganizerMemberFactory,
    taken_down_club,
    verified_organizer,
)
from apps.events.tests.factories import EventFactory
from apps.matches import club_matches
from apps.matches.models import (
    FlagReason,
    FlagResolution,
    Game,
    Match,
    MatchFlag,
    MatchFormat,
    MatchParticipant,
    MatchStatus,
    Team,
)
from apps.matches.services import PLAYERS_PER_TEAM
from apps.matches.tests.factories import MatchFactory, raw_update
from apps.matches.workflow import edit_match
from apps.players import club_api
from apps.players.age import is_adult
from apps.players.api import SEARCH_MAX_LIMIT
from apps.players.models import PRIVACY_SETTINGS, ClubMembership, Player, PlayerPrivacy
from apps.players.tests.factories import PlayerFactory
from apps.public_ids.codes import CodeType, generate
from config.throttling import FixedWindowThrottle

pytestmark = pytest.mark.django_db

CLUBS = "/api/v1/clubs"
ME_PLAYER = "/api/v1/me/player"
THROTTLED = {"code": "throttled", "message": "Too many requests.", "errors": []}
EMPTY = {"items": [], "count": 0}
# Half a minute into a minute, and hours into a day.
PINNED_NOW = float(20_833 * 86_400 + 8 * 3_600 + 30)
OLDER = date(2026, 5, 1)
NEWEST = date(2026, 6, 1)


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


def adults(count: int) -> list[Player]:
    """Players who show their Clubs, as a new adult does."""
    return [PlayerFactory.create() for _ in range(count)]


def played(
    club: Club | None,
    players: Sequence[Player] | None = None,
    *,
    status: MatchStatus = MatchStatus.CONFIRMED,
    **values: Any,
) -> Match:
    """A match at ``club``, the first half of ``players`` against the rest:
    two for singles, four for doubles."""
    lineup = adults(2) if players is None else list(players)
    side = len(lineup) // 2
    values.setdefault("played_on", OLDER)
    match: Match = MatchFactory.create(
        club=club,
        format=MatchFormat.SINGLES if side == 1 else MatchFormat.DOUBLES,
        games=False,
        participants=False,
        **values,
    )
    for number, player in enumerate(lineup):
        MatchParticipant.objects.create(
            match=match, player=player, team=Team.A if number < side else Team.B
        )
    Game.objects.create(match=match, game_number=1, team_a_score=11, team_b_score=7)
    raw_update(match, status=status)
    match.refresh_from_db()
    return match


def path(club: Club | str) -> str:
    code = club if isinstance(club, str) else club.public_code
    return f"{CLUBS}/{code}/matches"


def get(client: Client, club: Club | str, **params: Any) -> Any:
    return client.get(path(club), params)


def members(client: Client, club: Club) -> Any:
    return client.get(f"{CLUBS}/{club.public_code}/members")


def ranking(client: Client, club: Club) -> Any:
    return client.get(
        f"{CLUBS}/{club.public_code}/rankings", {"rating_format": "doubles"}
    )


def codes(response: Any) -> list[str]:
    assert response.status_code == 200, response.json()
    return [item["code"] for item in response.json()["items"]]


def change_own_settings(player: Player, **settings: str) -> None:
    response = signed_in(player.account).patch(
        ME_PLAYER,
        data=json.dumps({"privacy": settings}),
        content_type="application/json",
    )
    assert response.status_code == 200, response.json()


def named(player: Player) -> dict[str, str]:
    return {"code": player.public_code, "display_name": player.display_name}


# Sign-in and the answer's shape


def test_sign_in_is_required(club: Club) -> None:
    assert Client().get(path(club)).status_code == 401


def test_the_whole_answer(viewer: Client, club: Club) -> None:
    event = EventFactory.create(club=club, name="Made-up Spring League")
    one, two = adults(2)
    singles = played(club, [one, two], event=event, played_on=NEWEST)
    four = adults(4)
    doubles = played(
        club, four, played_on=OLDER, scoring_type="rally", win_by=1, score_cap=15
    )
    Game.objects.create(match=doubles, game_number=2, team_a_score=4, team_b_score=11)

    response = get(viewer, club)

    assert response.status_code == 200
    assert "no-store" in response["Cache-Control"]
    assert response.json() == {
        "items": [
            {
                "code": singles.public_code,
                "format": "singles",
                "played_on": "2026-06-01",
                "best_of": 1,
                "scoring_type": "side_out",
                "game_target": 11,
                "win_by": 2,
                "score_cap": None,
                "team_a": [named(one)],
                "team_b": [named(two)],
                "games": [{"number": 1, "team_a": 11, "team_b": 7}],
                "event_name": "Made-up Spring League",
            },
            {
                "code": doubles.public_code,
                "format": "doubles",
                "played_on": "2026-05-01",
                "best_of": 1,
                "scoring_type": "rally",
                "game_target": 11,
                "win_by": 1,
                "score_cap": 15,
                "team_a": [named(four[0]), named(four[1])],
                "team_b": [named(four[2]), named(four[3])],
                "games": [
                    {"number": 1, "team_a": 11, "team_b": 7},
                    {"number": 2, "team_a": 4, "team_b": 11},
                ],
                "event_name": None,
            },
        ],
        "count": 2,
    }


def test_nothing_of_the_event_but_its_name_is_shown(viewer: Client, club: Club) -> None:
    event = EventFactory.create(club=club, organizer=verified_organizer())
    played(club, event=event)

    body = get(viewer, club).content.decode()

    assert json.dumps(event.name) in body
    for secret in (
        event.organizer.public_code,
        event.organizer.name,
        event.public_code,
    ):
        assert secret not in body


def test_everyone_gets_the_same_bytes(viewer: Client, club: Club) -> None:
    lineup = adults(4)
    played(club, lineup)
    admin = UserFactory.create()
    ClubRoleFactory.create(club=club, account=admin)

    answers = [
        get(client, club).content
        for client in (viewer, signed_in(admin), signed_in(lineup[0].account))
    ]

    assert len(codes(get(viewer, club))) == 1
    assert len(set(answers)) == 1


# Order and pages


def test_the_newest_date_is_first_then_the_newest_recorded(
    viewer: Client, club: Club
) -> None:
    lineup = adults(2)
    middle = played(club, lineup, played_on=date(2026, 5, 10))
    later_recorded = played(club, lineup, played_on=date(2026, 5, 10))
    oldest = played(club, lineup, played_on=date(2026, 5, 9))
    newest = played(club, lineup, played_on=date(2026, 5, 11))
    raw_update(middle, created_at=timezone.now() - timedelta(hours=1))

    assert codes(get(viewer, club)) == [
        match.public_code for match in (newest, later_recorded, middle, oldest)
    ]


def test_pages_never_overlap(viewer: Client, club: Club) -> None:
    lineup = adults(2)
    matches = [played(club, lineup) for _ in range(5)]
    # The primary key settles an equal date and time.
    for match in matches:
        raw_update(match, created_at=datetime(2026, 5, 2, tzinfo=UTC))

    pages = [get(viewer, club, limit=2, offset=offset) for offset in (0, 2, 4, 6)]

    assert [codes(page) for page in pages] == [
        [matches[4].public_code, matches[3].public_code],
        [matches[2].public_code, matches[1].public_code],
        [matches[0].public_code],
        [],
    ]
    assert [page.json()["count"] for page in pages] == [5] * 4


def test_a_page_names_no_more_players_than_the_member_list(
    viewer: Client, club: Club
) -> None:
    lineup = adults(4)
    for _ in range(6):
        played(club, lineup)

    default = get(viewer, club)

    assert len(codes(default)) == 5
    assert default.json()["count"] == 6
    assert len(codes(get(viewer, club, limit=5))) == 5
    assert get(viewer, club, limit=6).status_code == 422
    assert 5 * 2 * max(PLAYERS_PER_TEAM.values()) <= SEARCH_MAX_LIMIT


@pytest.mark.parametrize(
    ("page", "name"),
    [
        ({"limit": 0}, "limit"),
        ({"limit": 6}, "limit"),
        ({"offset": -1}, "offset"),
        ({"offset": 2**63}, "offset"),
    ],
)
def test_page_limits_are_refused(
    viewer: Client, club: Club, page: dict[str, int], name: str
) -> None:
    response = get(viewer, club, **page)

    assert response.status_code == 422
    [error] = response.json()["errors"]
    assert error["field"] == f"query.{name}"


def test_the_deepest_offset_is_an_empty_page(viewer: Client, club: Club) -> None:
    played(club)

    response = get(viewer, club, offset=2**63 - 1)

    assert response.json() == {"items": [], "count": 1}


# Which matches


@pytest.mark.parametrize(
    "status", [MatchStatus.PENDING, MatchStatus.DISPUTED, MatchStatus.VOIDED]
)
def test_only_a_confirmed_match_is_listed(
    viewer: Client, club: Club, status: MatchStatus
) -> None:
    played(club, status=status)

    assert get(viewer, club).json() == EMPTY


def test_a_match_that_does_not_name_the_club_is_not_listed(
    viewer: Client, club: Club
) -> None:
    lineup = adults(2)
    ClubMembership.objects.bulk_create(
        ClubMembership(player=player, club=club) for player in lineup
    )
    played(None, lineup)
    played(ClubFactory.create(), lineup)

    assert get(viewer, club).json() == EMPTY


def test_a_match_that_names_only_an_event_at_the_club_is_not_listed(
    viewer: Client, club: Club
) -> None:
    """As a results file records it: the Event has the Club, the match none."""
    event = EventFactory.create(club=club)
    played(None, event=event)
    assert get(viewer, club).json() == EMPTY

    names_the_club = played(club, event=event)
    assert codes(get(viewer, club)) == [names_the_club.public_code]


def test_a_held_match_is_left_out_until_its_flag_is_resolved(
    viewer: Client, club: Club
) -> None:
    lineup = adults(2)
    first, second = played(club, lineup), played(club, lineup, played_on=NEWEST)
    flag = MatchFlag.objects.create(
        match=second, reason=FlagReason.POSSIBLE_DUPLICATE, duplicate_of=first
    )

    assert get(viewer, club).json() == EMPTY

    MatchFlag.objects.filter(pk=flag.pk).update(
        resolution=FlagResolution.APPROVED, resolved_at=timezone.now()
    )
    assert codes(get(viewer, club)) == [second.public_code, first.public_code]


def test_a_corrected_match_is_listed_once_as_its_correction(
    viewer: Client, club: Club
) -> None:
    event = EventFactory.create(club=club, organizer=verified_organizer())
    ClubOrganizerGrantFactory.create(club=club, organizer=event.organizer)
    organizer = UserFactory.create()
    OrganizerMemberFactory.create(organizer=event.organizer, account=organizer)
    lineup = adults(2)
    wrong = played(club, lineup, event=event, submitted_by_user=organizer)

    correction = edit_match(
        wrong,
        actor=organizer,
        format=MatchFormat.SINGLES,
        team_a=lineup[:1],
        team_b=lineup[1:],
        games=((3, 11),),
        played_on=wrong.played_on,
    )

    response = get(viewer, club)
    assert codes(response) == [correction.public_code]
    assert response.json()["items"][0]["games"] == [
        {"number": 1, "team_a": 3, "team_b": 11}
    ]


def test_neither_player_search_nor_membership_matters(
    viewer: Client, club: Club
) -> None:
    lineup = adults(2)
    for player in lineup:
        change_own_settings(player, search_visibility="private")
    match = played(club, lineup)

    assert members(viewer, club).json()["count"] == 0
    assert codes(get(viewer, club)) == [match.public_code]


# Nobody learns that a match was left out


@dataclass(frozen=True)
class Hidden:
    """How a player is made, and what then keeps their matches out."""

    hide: Callable[[Player], object] = lambda player: None
    made: dict[str, Any] = field(default_factory=dict)
    # Whether the Account can still sign in.
    signs_in: bool = True


def _store(**settings: str) -> Callable[[Player], object]:
    return lambda player: PlayerPrivacy.objects.filter(player=player).update(**settings)


def _clear(*names: str) -> Callable[[Player], object]:
    # ``update`` leaves the Account active and every setting as it is.
    return lambda player: Player.objects.filter(pk=player.pk).update(
        **dict.fromkeys(names)
    )


HIDDEN = {
    "club_private": Hidden(
        lambda player: change_own_settings(player, club_visibility="private")
    ),
    "minor": Hidden(made={"minor": True}),
    # A release before Club members let them show their home club.
    "minor_showing_clubs": Hidden(
        _store(club_visibility="signed_in"), made={"minor": True}
    ),
    "minor_showing_everything": Hidden(
        _store(**dict.fromkeys(PRIVACY_SETTINGS, "signed_in")), made={"minor": True}
    ),
    "no_birth_date": Hidden(_clear("birth_year", "birth_month")),
    "no_birth_year": Hidden(_clear("birth_year")),
    "no_birth_month": Hidden(_clear("birth_month")),
    "inactive": Hidden(
        lambda player: User.objects.filter(pk=player.account_id).update(
            is_active=False
        ),
        signs_in=False,
    ),
    "deleted": Hidden(
        lambda player: delete_account(player.account, actor=player.account),
        signs_in=False,
    ),
    "no_privacy_row": Hidden(
        lambda player: PlayerPrivacy.objects.filter(player=player).delete()
    ),
}


def answers(client: Client, club: Club) -> list[bytes]:
    found = [
        get(client, club),
        get(client, club, limit=1),
        get(client, club, limit=1, offset=1),
        get(client, club, limit=2),
        get(client, club, limit=1, offset=2),
    ]
    assert [answer.status_code for answer in found] == [200] * len(found)
    return [answer.content for answer in found]


@pytest.mark.parametrize("case", HIDDEN.values(), ids=HIDDEN.keys())
def test_a_hidden_player_leaves_no_trace(
    viewer: Client, club: Club, case: Hidden
) -> None:
    """The Club answers as it did before the match was ever played there."""
    shown = [played(club, played_on=day) for day in (date(2026, 5, 2), OLDER)]
    without_the_match = answers(viewer, club)
    [other], player = adults(1), PlayerFactory.create(**case.made)
    # Newest, so a gap in a page or an offset would show.
    played(club, [other, player], played_on=NEWEST)
    case.hide(player)
    admin = UserFactory.create()
    ClubRoleFactory.create(club=club, account=admin)

    viewers = [viewer, signed_in(admin), signed_in(other.account)]
    if case.signs_in:
        viewers.append(signed_in(User.objects.get(pk=player.account_id)))
    for client in viewers:
        assert answers(client, club) == without_the_match
    assert codes(get(viewer, club)) == [match.public_code for match in shown]


@pytest.mark.parametrize("seat", range(4))
@pytest.mark.parametrize(
    "name", ["club_private", "minor_showing_clubs", "no_birth_date", "no_privacy_row"]
)
def test_one_hidden_player_of_four_is_enough(
    viewer: Client, club: Club, name: str, seat: int
) -> None:
    lineup = adults(4)
    lineup[seat] = PlayerFactory.create(**HIDDEN[name].made)
    played(club, lineup)
    HIDDEN[name].hide(lineup[seat])

    assert get(viewer, club).json() == EMPTY


def test_a_match_nothing_hides_is_listed(viewer: Client, club: Club) -> None:
    """The control for the two tests above: the same matches, not hidden."""
    singles = played(club, played_on=NEWEST)
    doubles = played(club, adults(4))

    assert codes(get(viewer, club)) == [singles.public_code, doubles.public_code]


def test_a_club_with_nothing_to_show_says_nothing(viewer: Client, club: Club) -> None:
    for case in HIDDEN.values():
        lineup = [PlayerFactory.create(**case.made), *adults(1)]
        played(club, lineup)
        case.hide(lineup[0])

    empty = get(viewer, ClubFactory.create())

    assert empty.json() == EMPTY
    assert get(viewer, club).content == empty.content


def test_a_match_recorded_during_the_age_check_does_not_slip_in(
    viewer: Client, club: Club, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its player was never read, so nobody knows that they are an adult."""
    shown = played(club)
    minor = PlayerFactory.create(minor=True)
    _store(club_visibility="signed_in")(minor)
    lineup = [minor, *adults(1)]

    def record_one_first(*args: Any) -> bool:
        if not Match.objects.filter(participants__player=minor).exists():
            played(club, lineup, played_on=NEWEST)
        return is_adult(*args)

    monkeypatch.setattr(club_matches, "is_adult", record_one_first)

    assert codes(get(viewer, club)) == [shown.public_code]
    assert Match.objects.filter(club=club).count() == 2


# The age, today's


@pytest.mark.parametrize(
    ("now", "listed"),
    [
        # Born in June 2008, so 18 once June 30 has begun at UTC-12.
        (datetime(2026, 6, 30, 11, 59, tzinfo=UTC), False),
        (datetime(2026, 6, 30, 12, 0, tzinfo=UTC), True),
    ],
)
def test_the_eighteenth_birthday_counts_from_the_age_limit_date(
    viewer: Client,
    club: Club,
    monkeypatch: pytest.MonkeyPatch,
    now: datetime,
    listed: bool,
) -> None:
    player = PlayerFactory.create(birth_year=2008, birth_month=6)
    _store(club_visibility="signed_in")(player)
    # Played before the birthday: the age is the one on the day of the read.
    match = played(club, [player, *adults(1)], played_on=date(2026, 5, 1))
    monkeypatch.setattr(timezone, "now", lambda: now)
    client = signed_in(UserFactory.create())

    assert codes(get(client, club)) == ([match.public_code] if listed else [])


# The next request


def test_a_setting_counts_from_the_next_request(viewer: Client, club: Club) -> None:
    lineup = adults(2)
    match = played(club, lineup)
    assert codes(get(viewer, club)) == [match.public_code]

    change_own_settings(lineup[1], club_visibility="private")
    assert codes(get(viewer, club)) == []

    change_own_settings(lineup[1], club_visibility="signed_in")
    assert codes(get(viewer, club)) == [match.public_code]


# Which Clubs


def test_a_club_that_is_not_shown_is_one_404(viewer: Client) -> None:
    down = taken_down_club()
    played(down)

    found = [
        get(viewer, code)
        for code in (down.public_code, generate(CodeType.CLUB), "C-NOTACODE")
    ]

    assert [answer.status_code for answer in found] == [404] * 3
    assert len({answer.content for answer in found}) == 1


def test_a_taken_down_clubs_matches_are_for_its_own_admins(viewer: Client) -> None:
    down = taken_down_club()
    lineup = adults(2)
    match = played(down, lineup)
    admin = UserFactory.create()
    ClubRoleFactory.create(club=down, account=admin)

    assert get(signed_in(lineup[0].account), down).status_code == 404
    assert codes(get(signed_in(admin), down)) == [match.public_code]

    Club.objects.filter(pk=down.pk).update(taken_down_at=None)
    assert codes(get(viewer, down)) == [match.public_code]


# Queries


def queries(client: Client, club: Club) -> list[str]:
    with CaptureQueriesContext(connection) as captured:
        assert get(client, club).status_code == 200
    return [query["sql"] for query in captured.captured_queries]


def test_the_queries_do_not_grow_with_the_matches_or_players(
    viewer: Client, club: Club
) -> None:
    organizer = verified_organizer()
    lineup = adults(4)
    played(club, lineup, event=EventFactory.create(club=club, organizer=organizer))
    queries(viewer, club)
    one = queries(viewer, club)
    for _ in range(4):
        played(club, lineup, event=EventFactory.create(club=club, organizer=organizer))
    few_players = queries(viewer, club)
    for _ in range(4):
        played(club, adults(4), played_on=NEWEST)
    many_players = queries(viewer, club)

    assert len(one) == len(few_players) == len(many_players)


def test_only_the_age_is_read_from_the_encrypted_columns(
    viewer: Client, club: Club
) -> None:
    played(club, adults(4), event=EventFactory.create(club=club))

    found = queries(viewer, club)

    assert not [
        sql
        for sql in found
        if re.search(r'"(first_name|last_name|gender_division)"', sql)
    ]
    assert len([sql for sql in found if re.search(r'"birth_(year|month)"', sql)]) == 1
    assert not [sql for sql in found if "clubs_organizer" in sql]
    # No Account's address is needed: every player shown is active.
    signed_in_reads = [sql for sql in found if '"matches_match' in sql]
    assert not [sql for sql in signed_in_reads if '"email"' in sql]


# The throttle


def test_the_three_lists_of_a_club_share_a_minute_limit(
    viewer: Client, club: Club, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(FixedWindowThrottle, "timer", staticmethod(lambda: PINNED_NOW))
    for _ in range(10):
        for ask in (get, members, ranking):
            assert ask(viewer, club).status_code == 200

    for ask in (get, members, ranking):
        refused = ask(viewer, club)
        assert refused.status_code == 429
        assert refused.json() == THROTTLED
        assert int(refused["Retry-After"]) == 30
    # The Account's other requests, and other Accounts, have their own.
    assert viewer.get("/api/v1/accounts/me").status_code == 200
    assert get(signed_in(UserFactory.create()), club).status_code == 200


def test_the_three_lists_of_a_club_share_a_day_limit(
    viewer: Client, club: Club, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(club_api, "SEARCH_DAY_LIMIT", 3)
    now = [PINNED_NOW]
    monkeypatch.setattr(FixedWindowThrottle, "timer", staticmethod(lambda: now[0]))

    statuses = []
    for ask in (get, members, ranking, get, members, ranking):
        statuses.append(ask(viewer, club).status_code)
        now[0] += 60

    assert statuses == [200, 200, 200, 429, 429, 429]
