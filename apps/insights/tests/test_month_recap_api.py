"""The month recap at /api/v1/me/insights/recap/month (#782).

A signed-in Account's own Player only: one calendar month of their counted
matches, counted as in the season recap (``test_recap_api.py``), with their
stored ratings before and after the month. Made-up data only.
"""

import secrets
from collections.abc import Iterator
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
from apps.insights.recap import month_recap
from apps.insights.tests.test_recap_api import (
    EVEN,
    LOST,
    WON,
    play,
    rated,
    signed_in,
    stored,
    truncated,
    with_times,
)
from apps.matches.models import FlagReason, MatchFlag, MatchStatus, RatingFormat, Team
from apps.matches.tests.factories import raw_update
from apps.partners.scopes import Scope
from apps.partners.tests.factories import approved_application
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory

if TYPE_CHECKING:
    from pytest_django import DjangoAssertNumQueries

pytestmark = pytest.mark.django_db

PATH = "/api/v1/me/insights/recap/month"
SEPTEMBER = {"year": 2026, "month": 9}
DAY = date(2026, 9, 10)
ONE_DAY = timedelta(days=1)
AUGUST = date(2026, 8, 20)
EMPTY = {
    "year": 2026,
    "month": 9,
    "state": "empty",
    "minimum": 3,
    "needed": 3,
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


def ask(client: Client, year: int = 2026, month: int = 9) -> Any:
    return client.get(PATH, {"year": year, "month": month})


def recap(client: Client, year: int = 2026, month: int = 9) -> dict[str, Any]:
    response = ask(client, year, month)
    assert response.status_code == 200, response.content
    body: dict[str, Any] = response.json()
    return body


# The operation


def test_the_operation_is_get_my_month_recap() -> None:
    from config.api import api

    operation = api.get_openapi_schema()["paths"][PATH]["get"]
    assert operation["operationId"] == "get_my_month_recap"
    assert operation["tags"] == ["insights"]
    assert [(p["name"], p["required"]) for p in operation["parameters"]] == [
        ("year", True),
        ("month", True),
    ]


@pytest.mark.parametrize(
    ("changed", "field"),
    [
        ({"year": None}, "query.year"),
        ({"year": "0"}, "query.year"),
        ({"year": "10000"}, "query.year"),
        ({"year": "last"}, "query.year"),
        ({"month": None}, "query.month"),
        ({"month": "0"}, "query.month"),
        ({"month": "13"}, "query.month"),
        ({"month": "september"}, "query.month"),
        ({"month": ""}, "query.month"),
    ],
)
def test_a_missing_or_impossible_month_is_refused(
    client: Client, changed: dict[str, str | None], field: str
) -> None:
    params = {k: v for k, v in {**SEPTEMBER, **changed}.items() if v is not None}

    response = client.get(PATH, params)

    assert response.status_code == 422
    assert [e["field"] for e in response.json()["errors"]] == [field]


@pytest.mark.parametrize(("year", "month"), [(1, 1), (9999, 12)])
def test_the_first_and_last_months_are_answered(
    client: Client, year: int, month: int
) -> None:
    assert recap(client, year, month) == {**EMPTY, "year": year, "month": month}


# The counts


def test_a_month_is_summed_up_over_singles_and_doubles(
    client: Client, me: Player
) -> None:
    partner = PlayerFactory.create()
    play(me, games=((11, 9), (9, 11), (11, 8)), on=DAY)
    play(me, games=((9, 11),), partner=partner, team=Team.B, on=DAY)
    play(me, partner=partner, on=DAY + ONE_DAY)
    play(me, doubles=True, on=DAY + ONE_DAY)
    play(me, games=((12, 10), (5, 11), (3, 11)), on=DAY + 2 * ONE_DAY)

    # Close: 11-9 won, 9-11 lost, 9-11 won from team B, 12-10 won.
    assert recap(client) == {
        "year": 2026,
        "month": 9,
        "state": "ready",
        "minimum": 3,
        "needed": 0,
        "matches_played": 5,
        "days_played": 3,
        "best_win_streak": 4,
        "close_games": {"won": 3, "lost": 1},
        "partner": {"matches_together": 2, "doubles_matches": 3},
        "ratings": [],
    }


def test_the_month_is_by_the_date_played_as_recorded(
    client: Client, me: Player
) -> None:
    play(me, on=date(2026, 8, 31))
    play(me, on=date(2026, 9, 1))
    # Late on 30 September where it was played, 1 October in UTC.
    play(
        me,
        on=date(2026, 9, 30),
        played_at=datetime(2026, 10, 1, 4, 0, tzinfo=UTC),
        played_at_utc_offset=-300,
    )
    play(me, on=date(2026, 10, 1))
    # The same month of another year.
    play(me, on=date(2025, 9, 15))

    played = {
        month: recap(client, month=month)["matches_played"] for month in range(7, 12)
    }
    assert played == {7: 0, 8: 1, 9: 2, 10: 1, 11: 0}


def test_a_leap_day_is_in_february(client: Client, me: Player) -> None:
    play(me, on=date(2028, 2, 29))
    play(me, on=date(2028, 3, 1))

    assert recap(client, 2028, 2)["matches_played"] == 1
    assert recap(client, 2028, 3)["matches_played"] == 1


def test_december_ends_with_the_year(client: Client, me: Player) -> None:
    play(me, on=date(2026, 12, 31))
    play(me, on=date(2027, 1, 1))

    assert recap(client, 2026, 12)["matches_played"] == 1
    assert recap(client, 2027, 1)["matches_played"] == 1


def test_a_streak_starts_new_each_month(client: Client, me: Player) -> None:
    play(me, on=date(2026, 8, 31))
    play(me, on=date(2026, 9, 1))
    play(me, games=EVEN, on=date(2026, 9, 2))
    play(me, on=date(2026, 9, 3))
    play(me, on=date(2026, 9, 4))
    play(me, games=LOST, on=date(2026, 9, 5))

    assert recap(client)["best_win_streak"] == 2


def test_the_partner_is_the_most_frequent_of_the_month(
    client: Client, me: Player
) -> None:
    in_august, in_september = PlayerFactory.create(), PlayerFactory.create()
    for _ in range(3):
        play(me, partner=in_august, on=AUGUST)
    play(me, partner=in_august, on=DAY)
    play(me, partner=in_september, on=DAY)
    play(me, partner=in_september, on=DAY)
    play(me, on=DAY)

    assert recap(client)["partner"] == {"matches_together": 2, "doubles_matches": 3}


def test_no_other_player_is_named(client: Client, me: Player) -> None:
    partner = PlayerFactory.create()
    matches = [play(me, partner=partner, on=DAY) for _ in range(3)]
    rated(me, DAY, 3, rating_format=RatingFormat.DOUBLES)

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
    play(me, games=((11, 9),), doubles=True, on=DAY, status=status)

    assert recap(client) == EMPTY


def test_a_held_match_is_left_out(client: Client, me: Player) -> None:
    earlier, later = play(me, on=DAY), play(me, on=DAY)
    MatchFlag.objects.create(
        match=later, reason=FlagReason.POSSIBLE_DUPLICATE, duplicate_of=earlier
    )

    assert recap(client) == EMPTY


def test_only_the_accounts_own_matches_count(client: Client) -> None:
    other = PlayerFactory.create()
    for _ in range(3):
        play(other, on=DAY)
    rated(other, DAY, 3)

    assert recap(client) == EMPTY


# How much there is to show


def test_two_matches_are_sparse_and_read_no_rating(client: Client, me: Player) -> None:
    for _ in range(2):
        play(me, doubles=True, on=DAY)
    rated(me, DAY, 2, rating_format=RatingFormat.DOUBLES)

    with CaptureQueriesContext(connection) as queries:
        body = recap(client)

    assert body == {
        **EMPTY,
        "state": "sparse",
        "needed": 1,
        "matches_played": 2,
        "days_played": 1,
        "best_win_streak": 2,
        "partner": {"matches_together": 1, "doubles_matches": 2},
    }
    assert not any("ratings_" in query["sql"] for query in queries.captured_queries)


def test_three_matches_are_ready_with_their_ratings(client: Client, me: Player) -> None:
    for _ in range(3):
        play(me, games=WON, on=DAY)
    rated(me, DAY, 3)

    body = recap(client)

    assert (body["state"], body["needed"]) == ("ready", 0)
    assert [r["rating_format"] for r in body["ratings"]] == ["singles"]


def test_an_account_with_no_player_gets_an_empty_recap() -> None:
    assert recap(signed_in(UserFactory.create())) == EMPTY


# The ratings


def test_the_ratings_are_the_stored_rows_before_and_after(
    client: Client, me: Player
) -> None:
    play(me, on=AUGUST)
    before = rated(me, AUGUST, 1, rating=3.4567891234, reliability=12.3456789)
    for _ in range(2):
        play(me, on=DAY)
    play(me, doubles=True, on=DAY)
    after = rated(me, DAY, 3, rating=3.7123456789, reliability=71.98765432)
    doubles = rated(me, DAY, 1, rating_format=RatingFormat.DOUBLES, rating=3.25)
    play(me, on=date(2026, 10, 2))
    rated(me, date(2026, 10, 2), 4, rating=3.9)

    assert with_times(recap(client)["ratings"]) == [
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


def test_a_voided_match_leaves_every_part(client: Client, me: Player) -> None:
    played = [play(me, games=((11, 9),), on=DAY + n * ONE_DAY) for n in range(4)]
    rated(me, played[-1].played_on, 4)
    before = recap(client)
    assert (before["best_win_streak"], len(before["ratings"])) == (4, 1)

    raw_update(played[1], status=MatchStatus.VOIDED)

    assert recap(client) == {
        **before,
        "matches_played": 3,
        "days_played": 3,
        "best_win_streak": 3,
        "close_games": {"won": 3, "lost": 0},
        "ratings": [],
    }


# Queries


def test_the_service_queries_do_not_grow_with_matches(
    me: Player, django_assert_num_queries: "DjangoAssertNumQueries"
) -> None:
    partner = PlayerFactory.create()
    for _ in range(3):
        play(me, partner=partner, on=DAY)
    rated(me, DAY, 3, rating_format=RatingFormat.DOUBLES)
    # The matches, the partner, and the ratings' four.
    with django_assert_num_queries(6):
        assert month_recap(me.account, 2026, 9).matches_played == 3

    for played in range(4, 10):
        play(me, partner=partner, games=EVEN, on=DAY + ONE_DAY)
        rated(me, DAY + ONE_DAY, played, rating_format=RatingFormat.DOUBLES)
    with django_assert_num_queries(6):
        found = month_recap(me.account, 2026, 9)
    assert (found.matches_played, len(found.ratings)) == (9, 1)


def test_a_month_with_no_match_takes_one_query(
    me: Player, django_assert_num_queries: "DjangoAssertNumQueries"
) -> None:
    with django_assert_num_queries(1):
        assert month_recap(me.account, 2026, 9).matches_played == 0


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

    response = Client().get(PATH, SEPTEMBER, headers={"Authorization": f"Bearer {raw}"})

    assert response.status_code == 401
