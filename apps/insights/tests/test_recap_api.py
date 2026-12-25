"""The season recap at /api/v1/me/insights/recap (#737).

A signed-in Account's own Player only: one calendar year of their counted
matches as plain counts, a number for their most frequent partner, and
their stored ratings before and after the year. Made-up data only.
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
from apps.insights.recap import season_recap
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
from apps.ratings.models import RatingHistory
from apps.ratings.reliability import reliability_level
from apps.ratings.tests.factories import make_history

if TYPE_CHECKING:
    from pytest_django import DjangoAssertNumQueries

pytestmark = pytest.mark.django_db

PATH = "/api/v1/me/insights/recap"
YEAR = 2026
DAY = date(2026, 6, 1)
ONE_DAY = timedelta(days=1)
LAST_YEAR = date(2025, 11, 2)
WON = ((11, 5),)
LOST = ((5, 11),)
EVEN = ((11, 5), (5, 11))
EMPTY = {
    "year": YEAR,
    "state": "empty",
    "minimum": 5,
    "needed": 5,
    "matches_played": 0,
    "days_played": 0,
    "best_win_streak": 0,
    "close_games": {"won": 0, "lost": 0},
    "partner": None,
    "ratings": [],
}


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    # The throttles' counters live in the cache.
    cache.clear()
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
    **values: Any,
) -> Match:
    """A match of ``me`` on ``team`` with ``games`` as (team A, team B).

    Doubles when ``partner`` is given or ``doubles`` is set; a missing
    partner or opponent is a made-up player.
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
    for number, (a, b) in enumerate(games, start=1):
        Game.objects.create(
            match=match, game_number=number, team_a_score=a, team_b_score=b
        )
    raw_update(match, status=status)
    match.refresh_from_db()
    return match


def ask(client: Client, year: int = YEAR) -> Any:
    return client.get(PATH, {"year": year})


def recap(client: Client, year: int = YEAR) -> dict[str, Any]:
    response = ask(client, year)
    assert response.status_code == 200, response.content
    body: dict[str, Any] = response.json()
    return body


def rated(me: Player, last_played: date, played: int, **values: Any) -> RatingHistory:
    """A stored history row of ``me``, singles unless told otherwise."""
    values.setdefault("rating_format", RatingFormat.SINGLES)
    return make_history(me, last_played=last_played, matches_played=played, **values)


# The operation


def test_the_operation_is_get_my_season_recap() -> None:
    from config.api import api

    operation = api.get_openapi_schema()["paths"][PATH]["get"]
    assert operation["operationId"] == "get_my_season_recap"
    assert operation["tags"] == ["insights"]
    assert [p["name"] for p in operation["parameters"]] == ["year"]


@pytest.mark.parametrize(
    "params", [{}, {"year": "0"}, {"year": "10000"}, {"year": "last"}, {"year": ""}]
)
def test_a_missing_or_impossible_year_is_refused(
    client: Client, params: dict[str, str]
) -> None:
    response = client.get(PATH, params)

    assert response.status_code == 422
    assert [e["field"] for e in response.json()["errors"]] == ["query.year"]


@pytest.mark.parametrize("year", [1, 9999])
def test_the_first_and_last_years_are_answered(client: Client, year: int) -> None:
    assert recap(client, year) == {**EMPTY, "year": year}


# The counts


def test_a_year_is_summed_up_over_singles_and_doubles(
    client: Client, me: Player
) -> None:
    partner = PlayerFactory.create()
    play(me, games=((11, 9), (9, 11), (11, 8)), on=DAY)
    play(me, games=((9, 11),), partner=partner, team=Team.B, on=DAY)
    play(me, games=WON, partner=partner, on=DAY + ONE_DAY)
    play(me, games=((12, 10), (5, 11), (3, 11)), on=DAY + 2 * ONE_DAY)
    play(me, games=WON, on=DAY + 3 * ONE_DAY)

    # Close: 11-9 won, 9-11 lost, 9-11 won from team B, 12-10 won.
    assert recap(client) == {
        "year": YEAR,
        "state": "ready",
        "minimum": 5,
        "needed": 0,
        "matches_played": 5,
        "days_played": 4,
        "best_win_streak": 3,
        "close_games": {"won": 3, "lost": 1},
        "partner": {"matches_together": 2, "doubles_matches": 2},
        "ratings": [],
    }


def test_the_year_is_by_the_date_played_as_recorded(client: Client, me: Player) -> None:
    play(me, on=date(2025, 12, 31))
    play(me, on=date(2026, 1, 1))
    # Late on 31 December where it was played, 1 January 2027 in UTC.
    play(
        me,
        on=date(2026, 12, 31),
        played_at=datetime(2027, 1, 1, 4, 0, tzinfo=UTC),
        played_at_utc_offset=-300,
    )
    play(me, on=date(2027, 1, 1))

    played = {year: recap(client, year)["matches_played"] for year in range(2024, 2029)}
    assert played == {2024: 0, 2025: 1, 2026: 2, 2027: 1, 2028: 0}


def test_the_best_streak_is_in_the_order_played(client: Client, me: Player) -> None:
    # Recorded out of order: played, it is win, win, loss, win.
    play(me, games=WON, on=DAY + 3 * ONE_DAY)
    play(me, games=LOST, doubles=True, on=DAY + 2 * ONE_DAY)
    play(me, games=WON, sequence=2, on=DAY)
    play(me, games=WON, doubles=True, sequence=1, on=DAY)

    assert recap(client)["best_win_streak"] == 2


def test_a_match_that_is_neither_ends_the_streak(client: Client, me: Player) -> None:
    for offset, games in enumerate((WON, WON, EVEN, WON)):
        play(me, games=games, on=DAY + offset * ONE_DAY)

    assert recap(client)["best_win_streak"] == 2


def test_a_streak_starts_new_each_year(client: Client, me: Player) -> None:
    play(me, on=date(2025, 12, 31))
    play(me, on=date(2026, 1, 1))

    assert recap(client)["best_win_streak"] == 1


# The most frequent partner


def test_the_partner_is_the_most_frequent_of_several(
    client: Client, me: Player
) -> None:
    often, seldom = PlayerFactory.create(), PlayerFactory.create()
    play(me, partner=seldom)
    play(me, partner=often)
    play(me, partner=often, team=Team.B)
    play(me, partner=often, rating_format=RatingFormat.MIXED_DOUBLES)
    # Neither another year nor singles counts.
    play(me, partner=seldom, on=LAST_YEAR)
    play(me)

    assert recap(client)["partner"] == {"matches_together": 3, "doubles_matches": 4}


def test_a_frequent_opponent_is_not_the_partner(client: Client, me: Player) -> None:
    rivals = [PlayerFactory.create(), PlayerFactory.create()]
    for _ in range(3):
        play(me, doubles=True, opponents=rivals)

    assert recap(client)["partner"] == {"matches_together": 1, "doubles_matches": 3}


def test_a_singles_year_has_no_partner(client: Client, me: Player) -> None:
    play(me)

    assert recap(client)["partner"] is None


def test_no_other_player_is_named(client: Client, me: Player) -> None:
    partner = PlayerFactory.create()
    matches = [play(me, partner=partner) for _ in range(5)]
    rated(me, DAY, 5, rating_format=RatingFormat.DOUBLES)

    response = ask(client)

    body = response.json()
    assert body["state"] == "ready"
    assert body["ratings"]
    assert set(body) == set(EMPTY)
    assert set(body["partner"]) == {"matches_together", "doubles_matches"}
    text = response.content.decode()
    for match in matches:
        assert match.public_code not in text
        for one in match.participants.select_related("player"):
            assert one.player.public_code not in text
            assert one.player.display_name not in text


# Counted matches only


@pytest.mark.parametrize(
    "status", [MatchStatus.PENDING, MatchStatus.DISPUTED, MatchStatus.VOIDED]
)
def test_a_match_that_is_not_confirmed_is_left_out_everywhere(
    client: Client, me: Player, status: MatchStatus
) -> None:
    play(me, games=((11, 9),), doubles=True, status=status)

    assert recap(client) == EMPTY


def test_a_held_match_is_left_out(client: Client, me: Player) -> None:
    earlier, later = play(me), play(me)
    MatchFlag.objects.create(
        match=later, reason=FlagReason.POSSIBLE_DUPLICATE, duplicate_of=earlier
    )

    assert recap(client) == EMPTY


def test_a_voided_match_leaves_every_part(client: Client, me: Player) -> None:
    partner = PlayerFactory.create()
    close = ((11, 9),)
    played = [
        play(me, games=close, partner=partner, on=DAY + offset * ONE_DAY)
        for offset in range(6)
    ]
    rated(me, played[-1].played_on, 6, rating_format=RatingFormat.DOUBLES)
    before = recap(client)
    assert (before["best_win_streak"], len(before["ratings"])) == (6, 1)

    raw_update(played[2], status=MatchStatus.VOIDED)

    assert recap(client) == {
        **before,
        "matches_played": 5,
        "days_played": 5,
        "best_win_streak": 5,
        "close_games": {"won": 5, "lost": 0},
        "partner": {"matches_together": 5, "doubles_matches": 5},
        "ratings": [],
    }


def test_only_the_accounts_own_matches_count(client: Client, me: Player) -> None:
    other = PlayerFactory.create()
    for _ in range(5):
        play(other)
    rated(other, DAY, 5)

    assert recap(client) == EMPTY


# How much there is to show


def test_four_matches_are_sparse_and_read_no_rating(client: Client, me: Player) -> None:
    for _ in range(4):
        play(me, doubles=True)
    rated(me, DAY, 4, rating_format=RatingFormat.DOUBLES)

    with CaptureQueriesContext(connection) as queries:
        body = recap(client)

    assert body == {
        **EMPTY,
        "state": "sparse",
        "needed": 1,
        "matches_played": 4,
        "days_played": 1,
        "best_win_streak": 4,
        "partner": {"matches_together": 1, "doubles_matches": 4},
    }
    assert not any("ratings_" in query["sql"] for query in queries.captured_queries)


def test_five_matches_are_ready_with_their_ratings(client: Client, me: Player) -> None:
    for _ in range(5):
        play(me)
    rated(me, DAY, 5)

    body = recap(client)

    assert (body["state"], body["needed"]) == ("ready", 0)
    assert [r["rating_format"] for r in body["ratings"]] == ["singles"]


def test_an_account_with_no_player_gets_an_empty_recap() -> None:
    assert recap(signed_in(UserFactory.create())) == EMPTY


# The ratings


def stored(row: RatingHistory) -> dict[str, Any]:
    """``row`` as the recap gives it, every value as stored."""
    return {
        "rating": row.rating,
        "reliability": row.reliability,
        "reliability_level": reliability_level(
            row.reliability, established=row.established
        ).value,
        "provisional": row.provisional,
        "established": row.established,
        "spec_version": row.spec_version,
        "demonstration": True,
        "official": True,
        "recorded_at": row.created_at,
    }


def with_times(ratings: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """``ratings`` with each ``recorded_at`` as a datetime, to compare."""
    for entry in ratings:
        for part in filter(None, (entry["before"], entry["after"])):
            text = part["recorded_at"]
            assert isinstance(text, str)
            part["recorded_at"] = datetime.fromisoformat(text)
    return ratings


def truncated(row: RatingHistory) -> RatingHistory:
    """``row`` with its time cut to the milliseconds JSON carries."""
    at = row.created_at
    row.created_at = at.replace(microsecond=at.microsecond // 1000 * 1000)
    return row


def test_the_ratings_are_the_stored_rows_before_and_after(
    client: Client, me: Player
) -> None:
    play(me, on=LAST_YEAR)
    before = rated(me, LAST_YEAR, 1, rating=3.4567891234, reliability=12.3456789)
    for _ in range(4):
        play(me)
    play(me, doubles=True)
    after = rated(
        me,
        DAY,
        5,
        rating=3.7123456789,
        reliability=71.98765432,
        established=True,
        calculated_as_of=DAY,
        spec_version="made-up-2",
    )
    doubles = rated(me, DAY, 1, rating_format=RatingFormat.DOUBLES, rating=3.25)

    ratings = with_times(recap(client)["ratings"])

    assert ratings == [
        {
            "rating_format": "singles",
            "first_rated": False,
            "before": stored(truncated(before)),
            "after": stored(truncated(after)),
        },
        {
            "rating_format": "doubles",
            "first_rated": True,
            "before": None,
            "after": stored(truncated(doubles)),
        },
    ]
    assert ratings[0]["after"]["provisional"] is False
    assert ratings[0]["before"]["provisional"] is True


# Queries


def test_the_service_queries_do_not_grow_with_matches(
    me: Player, django_assert_num_queries: "DjangoAssertNumQueries"
) -> None:
    partner = PlayerFactory.create()
    for _ in range(5):
        play(me, partner=partner)
    rated(me, DAY, 5, rating_format=RatingFormat.DOUBLES)
    # The matches, the partner, and the ratings' four.
    with django_assert_num_queries(6):
        assert season_recap(me.account, YEAR).matches_played == 5

    for played in range(6, 12):
        play(me, partner=partner, games=EVEN, on=DAY + ONE_DAY)
        rated(me, DAY + ONE_DAY, played, rating_format=RatingFormat.DOUBLES)
    with django_assert_num_queries(6):
        found = season_recap(me.account, YEAR)
    assert (found.matches_played, len(found.ratings)) == (11, 1)


def test_a_year_with_no_match_takes_one_query(
    me: Player, django_assert_num_queries: "DjangoAssertNumQueries"
) -> None:
    with django_assert_num_queries(1):
        assert season_recap(me.account, YEAR).matches_played == 0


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
        PATH, {"year": YEAR}, headers={"Authorization": f"Bearer {raw}"}
    )

    assert response.status_code == 401
