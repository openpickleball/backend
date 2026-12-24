"""The insights summary at /api/v1/me/insights/summary (#725).

A signed-in Account's own Player only: their counted matches in one
format, close games, comebacks, deciding games, points, streaks, and variety
of play, as plain counts with no rating. Made-up data only.
"""

import secrets
from collections.abc import Iterator, Sequence
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest
from django.core.cache import cache
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from oauth2_provider.models import get_access_token_model, set_token_value

from apps.accounts.tests.factories import UserFactory
from apps.insights.personal import insights_summary
from apps.matches.models import (
    FlagReason,
    Game,
    Match,
    MatchFlag,
    MatchFormat,
    MatchParticipant,
    MatchStatus,
    RatingFormat,
    Team,
)
from apps.matches.tests.factories import MatchFactory, raw_update
from apps.partners.scopes import Scope
from apps.partners.tests.factories import approved_application
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory

if TYPE_CHECKING:
    from pytest_django import DjangoAssertNumQueries

pytestmark = pytest.mark.django_db

PATH = "/api/v1/me/insights/summary"
NOW = datetime(2026, 6, 15, 12, 0, tzinfo=UTC)
DAY = date(2026, 6, 1)
ONE_DAY = timedelta(days=1)
WON = ((11, 5),)
LOST = ((5, 11),)
EVEN = ((11, 5), (5, 11))


@pytest.fixture(autouse=True)
def _frozen_clock_and_clear_cache(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    # The throttles' counters live in the cache.
    cache.clear()
    monkeypatch.setattr("apps.matches.services.timezone.now", lambda: NOW)
    yield
    cache.clear()


@pytest.fixture
def me() -> Player:
    return PlayerFactory.create()


@pytest.fixture
def client(me: Player) -> Client:
    return signed_in(me.account)


def signed_in(account: Any) -> Client:
    client = Client()
    client.force_login(account)
    return client


def play(
    me: Player,
    *,
    games: Sequence[tuple[int, int]] = WON,
    partner: Player | None = None,
    opponents: Sequence[Player] | None = None,
    doubles: bool = False,
    team: Team = Team.A,
    on: date = DAY,
    status: MatchStatus = MatchStatus.CONFIRMED,
    rating_format: RatingFormat | None = None,
    last_game_first: bool = False,
    **values: Any,
) -> Match:
    """A match of ``me`` on ``team`` with ``games`` as (team A, team B).

    Doubles when ``partner`` is given or ``doubles`` is set; a missing
    partner or opponent is a made-up player. ``last_game_first`` stores the
    games in reverse, each with its own number.
    """
    doubles = doubles or partner is not None
    size = 2 if doubles else 1
    match_format = MatchFormat.DOUBLES if doubles else MatchFormat.SINGLES
    match: Match = MatchFactory.create(
        games=False,
        participants=False,
        format=match_format,
        rating_format=rating_format or match_format.value,
        played_on=on,
        **values,
    )
    other = Team.B if team == Team.A else Team.A
    mine = [me] + ([partner or PlayerFactory.create()] if doubles else [])
    theirs = list(opponents or [PlayerFactory.create() for _ in range(size)])
    for player in mine:
        MatchParticipant.objects.create(match=match, player=player, team=team)
    for player in theirs:
        MatchParticipant.objects.create(match=match, player=player, team=other)
    numbered = list(enumerate(games, start=1))
    for number, (a, b) in reversed(numbered) if last_game_first else numbered:
        Game.objects.create(
            match=match, game_number=number, team_a_score=a, team_b_score=b
        )
    raw_update(match, status=status)
    match.refresh_from_db()
    return match


def series(
    me: Player, games: str, *, best_of: int = 3, team: Team = Team.A, **values: Any
) -> Match:
    """A match with one letter for each game, from the side of ``me``.

    W is a game won, L one lost, and T one with equal scores.
    """
    scores = {"W": (11, 5), "L": (5, 11), "T": (7, 7)}
    own_first = [scores[game] for game in games]
    return play(
        me,
        games=own_first if team == Team.A else [(b, a) for a, b in own_first],
        best_of=best_of,
        team=team,
        **values,
    )


def ask(client: Client, match_format: str | None = "singles") -> Any:
    params = {} if match_format is None else {"format": match_format}
    return client.get(PATH, params)


def summary(client: Client, match_format: str = "singles") -> dict[str, Any]:
    response = ask(client, match_format)
    assert response.status_code == 200, response.content
    body: dict[str, Any] = response.json()
    return body


def comebacks_of(body: dict[str, Any]) -> tuple[int, int]:
    """Comebacks, and the matches with game 1 lost."""
    return body["comebacks"]["won"], body["comebacks"]["matches_count"]


def deciding_games_of(body: dict[str, Any]) -> tuple[int, int]:
    """Deciding games won and lost."""
    return body["deciding_games"]["won"], body["deciding_games"]["lost"]


# The format


def test_the_operation_is_get_my_insights() -> None:
    from config.api import api

    schema = api.get_openapi_schema()
    operation = schema["paths"][PATH]["get"]
    assert operation["operationId"] == "get_my_insights"
    assert operation["tags"] == ["insights"]


@pytest.mark.parametrize("params", [{}, {"format": "mixed_doubles"}])
def test_a_missing_or_unknown_format_is_refused(
    client: Client, params: dict[str, str]
) -> None:
    response = client.get(PATH, params)

    assert response.status_code == 422
    assert [e["field"] for e in response.json()["errors"]] == ["query.format"]


def test_every_doubles_match_counts_under_doubles(client: Client, me: Player) -> None:
    mixed = play(me, doubles=True, rating_format=RatingFormat.MIXED_DOUBLES, sequence=1)
    plain = play(me, doubles=True, sequence=2)
    play(me)

    body = summary(client, "doubles")

    assert body["format"] == "doubles"
    assert [m["code"] for m in body["matches"]] == [
        mixed.public_code,
        plain.public_code,
    ]


def test_a_doubles_match_does_not_count_under_singles(
    client: Client, me: Player
) -> None:
    play(me, doubles=True)
    single = play(me)

    assert [m["code"] for m in summary(client)["matches"]] == [single.public_code]


# Counted matches only


@pytest.mark.parametrize(
    "status", [MatchStatus.PENDING, MatchStatus.DISPUTED, MatchStatus.VOIDED]
)
def test_a_match_that_is_not_confirmed_is_left_out_everywhere(
    client: Client, me: Player, status: MatchStatus
) -> None:
    play(me, games=((9, 11), (11, 9), (11, 9)), best_of=3, status=status)

    body = summary(client)

    assert body["matches"] == []
    assert body["close_games"]["won"] == 0
    assert comebacks_of(body) == (0, 0)
    assert deciding_games_of(body) == (0, 0)
    assert body["points"]["won"] == 0
    assert body["streaks"]["best_win"] == 0
    assert body["variety"]["opponents"] == 0


def test_a_held_match_is_left_out(client: Client, me: Player) -> None:
    earlier, later = series(me, "LWW"), series(me, "LWW")
    MatchFlag.objects.create(
        match=later, reason=FlagReason.POSSIBLE_DUPLICATE, duplicate_of=earlier
    )

    body = summary(client)

    assert body["matches"] == []
    assert comebacks_of(body) == (0, 0)
    assert deciding_games_of(body) == (0, 0)


def test_only_the_accounts_own_matches_count(client: Client, me: Player) -> None:
    other = PlayerFactory.create()
    series(other, "LWW")
    mine = play(me)

    body = summary(client)

    assert [m["code"] for m in body["matches"]] == [mine.public_code]
    assert comebacks_of(body) == (0, 0)
    assert deciding_games_of(body) == (0, 0)


# The matches


def test_matches_are_oldest_first_with_result_and_points(
    client: Client, me: Player
) -> None:
    later = play(me, games=((11, 9), (8, 11), (11, 4)), on=DAY + ONE_DAY)
    first = play(me, games=LOST, on=DAY, sequence=1)
    second = play(me, games=((11, 7),), team=Team.B, on=DAY, sequence=2)
    even = play(me, games=EVEN, on=DAY + 2 * ONE_DAY)

    assert summary(client)["matches"] == [
        {
            "code": first.public_code,
            "played_on": "2026-06-01",
            "result": "loss",
            "points_won": 5,
            "points_lost": 11,
        },
        {
            "code": second.public_code,
            "played_on": "2026-06-01",
            "result": "loss",
            "points_won": 7,
            "points_lost": 11,
        },
        {
            "code": later.public_code,
            "played_on": "2026-06-02",
            "result": "win",
            "points_won": 30,
            "points_lost": 24,
        },
        {
            "code": even.public_code,
            "played_on": "2026-06-03",
            "result": "neither",
            "points_won": 16,
            "points_lost": 16,
        },
    ]


def at(hour: int) -> dict[str, Any]:
    """A time of play on DAY, in UTC."""
    return {
        "played_at": datetime(2026, 6, 1, hour, 0, tzinfo=UTC),
        "played_at_utc_offset": 0,
    }


def test_matches_on_one_day_are_in_the_order_played_not_recorded(
    client: Client, me: Player
) -> None:
    afternoon = play(me, games=LOST, **at(15))
    morning = play(me, games=WON, **at(9))
    untimed = play(me, games=WON)

    body = summary(client)

    # Untimed first, then by the time played, as the ledger orders them.
    assert [m["code"] for m in body["matches"]] == [
        untimed.public_code,
        morning.public_code,
        afternoon.public_code,
    ]
    assert body["streaks"]["current_result"] == "loss"
    assert body["streaks"]["current_length"] == 1


def test_untimed_matches_on_one_day_follow_their_sequence(
    client: Client, me: Player
) -> None:
    second = play(me, games=LOST, sequence=2)
    first = play(me, games=WON, sequence=1)

    body = summary(client)

    assert [m["code"] for m in body["matches"]] == [
        first.public_code,
        second.public_code,
    ]
    assert body["streaks"]["current_result"] == "loss"


def test_matches_with_one_time_and_sequence_follow_their_code(
    client: Client, me: Player
) -> None:
    played = [play(me, **at(10)) for _ in range(4)]

    codes = [m["code"] for m in summary(client)["matches"]]

    assert codes == sorted(m.public_code for m in played)


def test_a_match_with_no_game_is_neither_with_no_points(
    client: Client, me: Player
) -> None:
    play(me, games=())

    [match] = summary(client)["matches"]
    assert (match["result"], match["points_won"], match["points_lost"]) == (
        "neither",
        0,
        0,
    )


# Close games


def test_close_games_are_won_by_one_or_two_points(client: Client, me: Player) -> None:
    play(me, games=((11, 9), (9, 11), (11, 8)))
    play(me, games=((12, 10), (15, 13), (14, 13)))
    play(me, games=((10, 12),), team=Team.B)
    play(me, games=((11, 11),))

    close = summary(client)["close_games"]

    # Won: 11-9, 12-10, 15-13, 14-13, and 10-12 on team B. Lost: 9-11.
    # Not close: 11-8 (by 3) and 11-11 (no winner).
    assert close == {
        "state": "ready",
        "minimum": 5,
        "needed": 0,
        "won": 5,
        "lost": 1,
        "share": 5 / 6,
    }


def test_close_games_under_the_minimum_are_sparse_with_no_share(
    client: Client, me: Player
) -> None:
    play(me, games=((11, 9), (9, 11), (11, 10), (12, 10)))

    close = summary(client)["close_games"]

    assert close == {
        "state": "sparse",
        "minimum": 5,
        "needed": 1,
        "won": 3,
        "lost": 1,
        "share": None,
    }


def test_exactly_five_close_games_are_ready(client: Client, me: Player) -> None:
    play(me, games=((11, 9), (9, 11), (11, 10), (12, 10), (13, 11)))

    assert summary(client)["close_games"] == {
        "state": "ready",
        "minimum": 5,
        "needed": 0,
        "won": 4,
        "lost": 1,
        "share": 4 / 5,
    }


def test_no_close_game_is_empty(client: Client, me: Player) -> None:
    play(me, games=((11, 3),))

    assert summary(client)["close_games"] == {
        "state": "empty",
        "minimum": 5,
        "needed": 5,
        "won": 0,
        "lost": 0,
        "share": None,
    }


# Comebacks and deciding games


@pytest.mark.parametrize("team", list(Team))
@pytest.mark.parametrize(
    ("best_of", "games", "comebacks", "deciding"),
    [
        # Every way to finish a best of 3.
        (3, "WW", (0, 0), (0, 0)),
        (3, "WLW", (0, 0), (1, 0)),
        (3, "WLL", (0, 0), (0, 1)),
        (3, "LWW", (1, 1), (1, 0)),
        (3, "LWL", (0, 1), (0, 1)),
        (3, "LL", (0, 1), (0, 0)),
        # A best of 5 is decided in game 5 only.
        (5, "WWW", (0, 0), (0, 0)),
        (5, "LWWW", (1, 1), (0, 0)),
        (5, "WLLL", (0, 0), (0, 0)),
        (5, "LLWWW", (1, 1), (1, 0)),
        (5, "WWLLL", (0, 0), (0, 1)),
        (5, "LWLWL", (0, 1), (0, 1)),
        # Ended early: the result goes by the games won so far.
        (3, "L", (0, 1), (0, 0)),
        (3, "LW", (0, 1), (0, 0)),
        (5, "LWW", (1, 1), (0, 0)),
        (5, "LW", (0, 1), (0, 0)),
        # A game with equal scores is neither won nor lost.
        (3, "TWW", (0, 0), (0, 0)),
        (3, "LWT", (0, 1), (0, 0)),
    ],
)
def test_comebacks_and_deciding_games_of_one_match(
    client: Client,
    me: Player,
    team: Team,
    best_of: int,
    games: str,
    comebacks: tuple[int, int],
    deciding: tuple[int, int],
) -> None:
    series(me, games, best_of=best_of, team=team)

    body = summary(client)

    assert comebacks_of(body) == comebacks
    assert deciding_games_of(body) == deciding


@pytest.mark.parametrize("games", ["W", "L"])
def test_a_best_of_one_is_in_neither_part(
    client: Client, me: Player, games: str
) -> None:
    series(me, games, best_of=1)

    body = summary(client)

    assert len(body["matches"]) == 1
    assert body["comebacks"]["state"] == "empty"
    assert body["deciding_games"]["state"] == "empty"


def test_games_are_read_by_number_not_in_the_order_stored(
    client: Client, me: Player
) -> None:
    series(me, "LWW", last_game_first=True)
    series(me, "WLL", last_game_first=True)

    body = summary(client)

    assert comebacks_of(body) == (1, 1)
    assert deciding_games_of(body) == (1, 1)


@pytest.mark.parametrize(
    ("played", "expected"),
    [
        (["WLW"], ("empty", 5, 0, 0, None)),
        (["LWW", "LL", "LL", "LWL"], ("sparse", 1, 1, 4, None)),
        (["LWW", "LL", "LL", "LWL", "LWW"], ("ready", 0, 2, 5, 2 / 5)),
    ],
)
def test_comebacks_need_five_matches_with_game_one_lost(
    client: Client,
    me: Player,
    played: list[str],
    expected: tuple[str, int, int, int, float | None],
) -> None:
    for games in played:
        series(me, games)

    state, needed, won, matches_count, share = expected
    assert summary(client)["comebacks"] == {
        "state": state,
        "minimum": 5,
        "needed": needed,
        "won": won,
        "matches_count": matches_count,
        "share": share,
    }


@pytest.mark.parametrize(
    ("played", "expected"),
    [
        (["LL", "WW"], ("empty", 5, 0, 0, None)),
        (["LWW", "WLW", "WLW", "WLL"], ("sparse", 1, 3, 1, None)),
        (["LWW", "WLW", "WLW", "WLL", "LWL"], ("ready", 0, 3, 2, 3 / 5)),
    ],
)
def test_deciding_games_need_five(
    client: Client,
    me: Player,
    played: list[str],
    expected: tuple[str, int, int, int, float | None],
) -> None:
    for games in played:
        series(me, games)

    state, needed, won, lost, share = expected
    assert summary(client)["deciding_games"] == {
        "state": state,
        "minimum": 5,
        "needed": needed,
        "won": won,
        "lost": lost,
        "share": share,
    }


def test_singles_and_doubles_keep_their_own_comebacks_and_deciding_games(
    client: Client, me: Player
) -> None:
    series(me, "LWW")
    series(me, "LWL", doubles=True)

    singles, doubles = summary(client), summary(client, "doubles")

    assert (comebacks_of(singles), deciding_games_of(singles)) == ((1, 1), (1, 0))
    assert (comebacks_of(doubles), deciding_games_of(doubles)) == ((0, 1), (0, 1))


# Points


def test_points_over_five_matches_are_ready_with_a_share(
    client: Client, me: Player
) -> None:
    for _ in range(4):
        play(me, games=((11, 5),))
    play(me, games=((2, 11),), team=Team.B)

    assert summary(client)["points"] == {
        "state": "ready",
        "minimum": 5,
        "needed": 0,
        "won": 55,
        "lost": 22,
        "share": 55 / 77,
    }


def test_points_under_five_matches_are_sparse(client: Client, me: Player) -> None:
    for _ in range(4):
        play(me, games=((11, 5),))

    assert summary(client)["points"] == {
        "state": "sparse",
        "minimum": 5,
        "needed": 1,
        "won": 44,
        "lost": 20,
        "share": None,
    }


def test_ready_points_with_no_point_played_have_no_share(
    client: Client, me: Player
) -> None:
    for _ in range(5):
        play(me, games=())

    points = summary(client)["points"]
    assert (points["state"], points["share"]) == ("ready", None)


# Streaks


def streaks_of(client: Client, me: Player, *played: Sequence[tuple[int, int]]) -> Any:
    for offset, games in enumerate(played):
        play(me, games=games, on=DAY + offset * ONE_DAY)
    return summary(client)["streaks"]


def test_the_current_streak_is_the_newest_run(client: Client, me: Player) -> None:
    streaks = streaks_of(client, me, WON, WON, LOST, WON, WON, WON)

    assert streaks == {
        "state": "ready",
        "minimum": 3,
        "needed": 0,
        "current_result": "win",
        "current_length": 3,
        "best_win": 3,
    }


def test_exactly_three_matches_make_streaks_and_variety_ready(
    client: Client, me: Player
) -> None:
    streaks = streaks_of(client, me, LOST, WON, WON)
    variety = summary(client)["variety"]

    assert streaks == {
        "state": "ready",
        "minimum": 3,
        "needed": 0,
        "current_result": "win",
        "current_length": 2,
        "best_win": 2,
    }
    assert (variety["state"], variety["needed"], variety["opponents"]) == (
        "ready",
        0,
        3,
    )


def test_a_newest_match_that_is_neither_has_no_current_streak(
    client: Client, me: Player
) -> None:
    streaks = streaks_of(client, me, WON, WON, EVEN)

    assert (
        streaks["current_result"],
        streaks["current_length"],
        streaks["best_win"],
    ) == (None, 0, 2)


def test_a_losing_streak_is_current_with_no_best_win(
    client: Client, me: Player
) -> None:
    streaks = streaks_of(client, me, LOST, LOST)

    assert streaks == {
        "state": "sparse",
        "minimum": 3,
        "needed": 1,
        "current_result": "loss",
        "current_length": 2,
        "best_win": 0,
    }


def test_a_match_that_is_neither_breaks_a_run_of_wins(
    client: Client, me: Player
) -> None:
    streaks = streaks_of(client, me, WON, WON, EVEN, WON)

    assert (
        streaks["current_result"],
        streaks["current_length"],
        streaks["best_win"],
    ) == ("win", 1, 2)


# Variety


def test_variety_counts_each_partner_and_opponent_once(
    client: Client, me: Player
) -> None:
    partner, other_partner = PlayerFactory.create(), PlayerFactory.create()
    them = [PlayerFactory.create(), PlayerFactory.create()]
    play(me, partner=partner, opponents=them)
    play(me, partner=partner, opponents=them, team=Team.B)
    play(me, partner=other_partner, opponents=[them[0], PlayerFactory.create()])

    assert summary(client, "doubles")["variety"] == {
        "state": "ready",
        "minimum": 3,
        "needed": 0,
        "partners": 2,
        "opponents": 3,
    }


def test_singles_variety_has_no_partners(client: Client, me: Player) -> None:
    rival = PlayerFactory.create()
    play(me, opponents=[rival])
    play(me, opponents=[rival])

    assert summary(client)["variety"] == {
        "state": "sparse",
        "minimum": 3,
        "needed": 1,
        "partners": None,
        "opponents": 1,
    }


def test_variety_leaves_out_a_match_that_does_not_count(
    client: Client, me: Player
) -> None:
    play(me, partner=PlayerFactory.create(), status=MatchStatus.PENDING)
    play(me, doubles=True)

    variety = summary(client, "doubles")["variety"]
    assert (variety["partners"], variety["opponents"]) == (1, 2)


# No player, no match


def test_an_account_with_no_player_gets_every_part_empty() -> None:
    body = summary(signed_in(UserFactory.create()), "doubles")

    assert body == {
        "format": "doubles",
        "matches": [],
        "close_games": {
            "state": "empty",
            "minimum": 5,
            "needed": 5,
            "won": 0,
            "lost": 0,
            "share": None,
        },
        "comebacks": {
            "state": "empty",
            "minimum": 5,
            "needed": 5,
            "won": 0,
            "matches_count": 0,
            "share": None,
        },
        "deciding_games": {
            "state": "empty",
            "minimum": 5,
            "needed": 5,
            "won": 0,
            "lost": 0,
            "share": None,
        },
        "points": {
            "state": "empty",
            "minimum": 5,
            "needed": 5,
            "won": 0,
            "lost": 0,
            "share": None,
        },
        "streaks": {
            "state": "empty",
            "minimum": 3,
            "needed": 3,
            "current_result": None,
            "current_length": 0,
            "best_win": 0,
        },
        "variety": {
            "state": "empty",
            "minimum": 3,
            "needed": 3,
            "partners": 0,
            "opponents": 0,
        },
    }


# Queries


def test_the_service_queries_do_not_grow_with_matches(
    me: Player, django_assert_num_queries: "DjangoAssertNumQueries"
) -> None:
    partner = PlayerFactory.create()
    play(me, partner=partner)
    with django_assert_num_queries(2):
        assert len(insights_summary(me.account, MatchFormat.DOUBLES).matches) == 1

    for offset in range(5):
        play(me, partner=partner, games=EVEN, on=DAY + offset * ONE_DAY)
    with django_assert_num_queries(2):
        assert len(insights_summary(me.account, MatchFormat.DOUBLES).matches) == 6


def test_the_requests_queries_do_not_grow_with_matches(
    client: Client, me: Player
) -> None:
    play(me)
    summary(client)
    with CaptureQueriesContext(connection) as one:
        assert len(summary(client)["matches"]) == 1

    for offset in range(5):
        play(me, games=((11, 9), (9, 11), (11, 10)), on=DAY + offset * ONE_DAY)
    with CaptureQueriesContext(connection) as many:
        assert len(summary(client)["matches"]) == 6

    assert len(many) == len(one)


def test_no_rating_is_read(client: Client, me: Player) -> None:
    play(me, doubles=True)
    with CaptureQueriesContext(connection) as queries:
        summary(client, "doubles")

    assert not any("ratings_" in query["sql"] for query in queries.captured_queries)


# Who may ask


def test_an_answer_is_not_stored(client: Client) -> None:
    response = ask(client)

    assert response.status_code == 200
    assert "no-store" in response["Cache-Control"]


def test_a_signed_out_request_gets_401() -> None:
    assert ask(Client()).status_code == 401


def test_an_inactive_account_gets_401(client: Client, me: Player) -> None:
    assert ask(client).status_code == 200
    me.account.is_active = False
    me.account.save(update_fields=["is_active"])

    assert ask(client).status_code == 401


def test_a_partner_token_gets_401() -> None:
    raw = secrets.token_urlsafe(32)
    token = get_access_token_model()(
        application=approved_application(),
        scope=" ".join(Scope),
        expires=timezone.now() + timedelta(hours=1),
    )
    set_token_value(token, raw)
    token.save()

    response = Client().get(
        PATH, {"format": "singles"}, headers={"Authorization": f"Bearer {raw}"}
    )

    assert response.status_code == 401
