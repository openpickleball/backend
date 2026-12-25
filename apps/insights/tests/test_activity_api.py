"""The activity calendar at /api/v1/me/insights/activity (#726).

A signed-in Account's own Player only: the counted matches on each day
played, by the date recorded with the match. Made-up data only.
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
from apps.insights.personal import matches_per_day
from apps.matches.models import (
    FlagReason,
    FlagResolution,
    Match,
    MatchFlag,
    MatchFormat,
    MatchStatus,
    Team,
)
from apps.matches.tests.factories import (
    MatchFactory,
    MatchParticipantFactory,
    raw_update,
)
from apps.partners.scopes import Scope
from apps.partners.tests.factories import approved_application
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory

if TYPE_CHECKING:
    from pytest_django import DjangoAssertNumQueries

pytestmark = pytest.mark.django_db

PATH = "/api/v1/me/insights/activity"
# Noon UTC: the latest local date anywhere on Earth is already the 16th.
NOW = datetime(2026, 6, 15, 12, 0, tzinfo=UTC)
LATEST = date(2026, 6, 16)
DAY = date(2026, 6, 1)
ONE_DAY = timedelta(days=1)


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
    *players: Player,
    on: date = DAY,
    team: Team = Team.A,
    status: MatchStatus = MatchStatus.CONFIRMED,
    **values: Any,
) -> Match:
    """A match with ``players`` together on ``team``, against made-up players."""
    match: Match = MatchFactory.create(
        games=False,
        participants=False,
        format=MatchFormat.DOUBLES if len(players) == 2 else MatchFormat.SINGLES,
        played_on=on,
        **values,
    )
    other = Team.B if team == Team.A else Team.A
    for player in players:
        MatchParticipantFactory.create(match=match, player=player, team=team)
        MatchParticipantFactory.create(match=match, team=other)
    raw_update(match, status=status)
    match.refresh_from_db()
    return match


def ask(client: Client, **params: Any) -> Any:
    return client.get(PATH, params)


def days(response: Any) -> list[tuple[str, int]]:
    assert response.status_code == 200, response.content
    return [(d["played_on"], d["matches_played"]) for d in response.json()["days"]]


# The counts


def test_each_day_played_has_its_count_oldest_first(client: Client, me: Player) -> None:
    play(me, on=date(2026, 6, 9))
    play(me, on=date(2026, 6, 2))
    play(me, on=date(2026, 6, 2), team=Team.B)
    play(me, PlayerFactory.create(), on=date(2026, 6, 2))

    response = ask(client, start_date="2026-06-01", end_date="2026-06-10")

    assert response.status_code == 200
    assert response.json() == {
        "start_date": "2026-06-01",
        "end_date": "2026-06-10",
        "days": [
            {"played_on": "2026-06-02", "matches_played": 3},
            {"played_on": "2026-06-09", "matches_played": 1},
        ],
    }


@pytest.mark.parametrize(
    "status", [MatchStatus.PENDING, MatchStatus.DISPUTED, MatchStatus.VOIDED]
)
def test_a_match_that_is_not_confirmed_is_left_out(
    client: Client, me: Player, status: MatchStatus
) -> None:
    play(me, status=status)
    play(me, on=DAY + ONE_DAY)

    assert days(ask(client)) == [("2026-06-02", 1)]


def test_a_held_match_counts_again_once_its_flag_is_resolved(
    client: Client, me: Player
) -> None:
    earlier, later = play(me), play(me)
    flag = MatchFlag.objects.create(
        match=later, reason=FlagReason.POSSIBLE_DUPLICATE, duplicate_of=earlier
    )
    assert days(ask(client)) == []

    MatchFlag.objects.filter(pk=flag.pk).update(
        resolution=FlagResolution.APPROVED, resolved_at=NOW
    )

    assert days(ask(client)) == [("2026-06-01", 2)]


def test_the_day_is_the_recorded_date_not_the_utc_day(
    client: Client, me: Player
) -> None:
    # 22:00 on June 1 at UTC-5 is 03:00 on June 2 in UTC.
    play(
        me,
        on=DAY,
        played_at=datetime(2026, 6, 2, 3, 0, tzinfo=UTC),
        played_at_utc_offset=-300,
    )

    assert days(ask(client)) == [("2026-06-01", 1)]


def test_only_the_accounts_own_matches_count(client: Client, me: Player) -> None:
    teammate = PlayerFactory.create()
    play(me, teammate)
    play(teammate)

    assert days(ask(client)) == [("2026-06-01", 1)]
    assert days(ask(signed_in(teammate.account))) == [("2026-06-01", 2)]


def test_the_service_takes_one_query(
    me: Player, django_assert_num_queries: "DjangoAssertNumQueries"
) -> None:
    play(me)
    with django_assert_num_queries(1):
        assert len(list(matches_per_day(me.account, DAY, LATEST))) == 1

    for offset in range(5):
        play(me, on=DAY + offset * ONE_DAY)
    with django_assert_num_queries(1):
        assert len(list(matches_per_day(me.account, DAY, LATEST))) == 5


def test_the_requests_queries_do_not_grow_with_matches(
    client: Client, me: Player
) -> None:
    play(me)
    ask(client)
    with CaptureQueriesContext(connection) as one:
        assert days(ask(client)) == [("2026-06-01", 1)]

    for offset in range(5):
        play(me, on=DAY + offset * ONE_DAY)
    with CaptureQueriesContext(connection) as many:
        assert len(days(ask(client))) == 5

    assert len(many) == len(one)


def test_an_account_with_no_player_gets_no_days() -> None:
    response = ask(signed_in(UserFactory.create()))

    assert days(response) == []


def test_a_range_with_no_match_gets_no_days(client: Client, me: Player) -> None:
    play(me, on=DAY)

    assert days(ask(client, start_date="2026-06-02")) == []


# The range


def test_the_default_range_is_the_year_up_to_the_latest_local_date(
    client: Client, me: Player
) -> None:
    first = LATEST - timedelta(days=365)
    play(me, on=LATEST)
    play(me, on=first)
    play(me, on=first - ONE_DAY)

    response = ask(client)

    assert days(response) == [(first.isoformat(), 1), (LATEST.isoformat(), 1)]
    assert response.json()["start_date"] == first.isoformat()
    assert response.json()["end_date"] == LATEST.isoformat()


def test_both_ends_are_included(client: Client, me: Player) -> None:
    for day in (1, 2, 3, 4):
        play(me, on=date(2026, 6, day))

    response = ask(client, start_date="2026-06-02", end_date="2026-06-03")

    assert days(response) == [("2026-06-02", 1), ("2026-06-03", 1)]


def test_an_end_alone_starts_365_days_before_it(client: Client) -> None:
    response = ask(client, end_date="2025-12-31")

    assert days(response) == []
    assert response.json()["start_date"] == "2024-12-31"


def test_a_start_alone_ends_on_the_latest_local_date(client: Client) -> None:
    response = ask(client, start_date="2026-06-01")

    assert days(response) == []
    assert response.json()["end_date"] == LATEST.isoformat()


def test_the_earliest_end_does_not_underflow(client: Client) -> None:
    response = ask(client, end_date="0001-01-01")

    assert days(response) == []
    assert response.json()["start_date"] == "0001-01-01"


def test_a_leap_year_of_366_days_is_accepted(client: Client) -> None:
    assert days(ask(client, start_date="2024-01-01", end_date="2024-12-31")) == []


@pytest.mark.parametrize(
    "params",
    [
        {"start_date": "2024-01-01", "end_date": "2025-01-01"},
        # Alone, a day more than a year before the latest local date.
        {"start_date": "2025-06-15"},
    ],
)
def test_a_range_over_a_year_is_refused(client: Client, params: dict[str, str]) -> None:
    response = ask(client, **params)

    assert response.status_code == 422
    assert response.json() == {
        "code": "validation_error",
        "message": "The request is not valid.",
        "errors": [
            {
                "field": "query.start_date",
                "code": "range_too_long",
                "message": "Ask for at most a year (366 days) at a time.",
            }
        ],
    }
    assert "no-store" in response["Cache-Control"]


@pytest.mark.parametrize(
    "params",
    [
        {"start_date": "2026-06-02", "end_date": "2026-06-01"},
        # Alone, after the latest local date.
        {"start_date": "2026-06-17"},
    ],
)
def test_an_end_before_the_start_is_refused(
    client: Client, params: dict[str, str]
) -> None:
    response = ask(client, **params)

    assert response.status_code == 422
    assert response.json()["errors"] == [
        {
            "field": "query.end_date",
            "code": "end_before_start",
            "message": "The end date cannot be before the start date.",
        }
    ]


@pytest.mark.parametrize("field", ["start_date", "end_date"])
def test_a_malformed_date_is_refused(client: Client, field: str) -> None:
    response = ask(client, **{field: "2026-13-45"})

    assert response.status_code == 422
    assert [e["field"] for e in response.json()["errors"]] == [f"query.{field}"]
    assert "2026-13-45" not in response.content.decode()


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

    response = Client().get(PATH, headers={"Authorization": f"Bearer {raw}"})

    assert response.status_code == 401
