"""The milestones reached at /api/v1/me/insights/milestones (#785).

A signed-in Account's own Player only: the steps their counted matches
reached, each with its date, and the next step of each kind, as plain
counts with no rating. Made-up data only.
"""

import secrets
from collections.abc import Iterator, Sequence
from datetime import date, timedelta
from typing import TYPE_CHECKING, Any

import pytest
from django.core.cache import cache
from django.db import connection
from django.db.models import Q
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from oauth2_provider.models import get_access_token_model, set_token_value

from apps.accounts.tests.factories import UserFactory
from apps.insights import milestones as service
from apps.insights.milestones import MILESTONE_STEPS, MilestoneKind, milestones
from apps.insights.personal import own_matches
from apps.matches.models import (
    FlagReason,
    Game,
    Match,
    MatchFlag,
    MatchFormat,
    MatchParticipant,
    MatchStatus,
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

PATH = "/api/v1/me/insights/milestones"
DAY = date(2026, 6, 1)
WON = ((11, 5),)
LOST = ((5, 11),)
EVEN = ((11, 5), (5, 11))
EMPTY = {"state": "empty", "minimum": 1, "needed": 1, "reached": [], "upcoming": []}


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


def day(number: int) -> date:
    """The ``number``th day of play, from 1."""
    return DAY + timedelta(days=number - 1)


def play(
    me: Player,
    *,
    games: Sequence[tuple[int, int]] = WON,
    partner: Player | None = None,
    opponents: Sequence[Player] | None = None,
    doubles: bool = False,
    on: date = DAY,
    status: MatchStatus = MatchStatus.CONFIRMED,
    **values: Any,
) -> Match:
    """A match of ``me`` on team A with ``games`` as (team A, team B).

    Doubles when ``partner`` is given or ``doubles`` is set; a missing
    partner or opponent is a made-up player.
    """
    doubles = doubles or partner is not None
    match_format = MatchFormat.DOUBLES if doubles else MatchFormat.SINGLES
    match: Match = MatchFactory.create(
        games=False,
        participants=False,
        format=match_format,
        rating_format=match_format.value,
        played_on=on,
        **values,
    )
    mine = [me] + ([partner or PlayerFactory.create()] if doubles else [])
    theirs = opponents or [PlayerFactory.create() for _ in mine]
    for team, players in ((Team.A, mine), (Team.B, theirs)):
        for player in players:
            MatchParticipant.objects.create(match=match, player=player, team=team)
    for number, (a, b) in enumerate(games, start=1):
        Game.objects.create(
            match=match, game_number=number, team_a_score=a, team_b_score=b
        )
    raw_update(match, status=status)
    match.refresh_from_db()
    return match


def ask(client: Client) -> dict[str, Any]:
    response = client.get(PATH)
    assert response.status_code == 200, response.content
    body: dict[str, Any] = response.json()
    return body


def reached(client: Client) -> list[tuple[str, int, str]]:
    return [(m["kind"], m["target"], m["reached_on"]) for m in ask(client)["reached"]]


def upcoming(client: Client) -> dict[str, tuple[int, int, int]]:
    """The target, count, and needed of each kind's next milestone."""
    return {
        m["kind"]: (m["target"], m["count"], m["needed"])
        for m in ask(client)["upcoming"]
    }


# The operation


def test_the_operation_is_get_my_milestones() -> None:
    from config.api import api

    operation = api.get_openapi_schema()["paths"][PATH]["get"]
    assert operation["operationId"] == "get_my_milestones"
    assert operation["tags"] == ["insights"]
    assert not operation["parameters"]


def test_the_steps_are_these() -> None:
    assert MILESTONE_STEPS == {
        MilestoneKind.MATCHES: (1, 10, 50, 100),
        MilestoneKind.WIN_STREAK: (3, 5, 10),
        MilestoneKind.PARTNERS: (5, 10, 25),
        MilestoneKind.OPPONENTS: (10, 25, 50),
    }


def test_the_first_match_is_a_milestone(client: Client, me: Player) -> None:
    play(me)

    assert ask(client) == {
        "state": "ready",
        "minimum": 1,
        "needed": 0,
        "reached": [{"kind": "matches", "target": 1, "reached_on": "2026-06-01"}],
        # Closest first, and the kinds' own order when two are as close.
        "upcoming": [
            {"kind": "win_streak", "target": 3, "count": 1, "needed": 2},
            {"kind": "partners", "target": 5, "count": 0, "needed": 5},
            {"kind": "matches", "target": 10, "count": 1, "needed": 9},
            {"kind": "opponents", "target": 10, "count": 1, "needed": 9},
        ],
    }


# Each kind, one under a step and at it


@pytest.mark.parametrize(
    ("kind", "target", "values"),
    [
        ("matches", 10, {"games": LOST}),
        ("win_streak", 3, {"games": WON}),
        ("partners", 5, {"games": LOST, "doubles": True}),
        ("opponents", 10, {"games": LOST}),
    ],
)
def test_a_step_is_reached_at_its_number_and_not_one_under(
    client: Client, me: Player, kind: str, target: int, values: dict[str, Any]
) -> None:
    for number in range(1, target):
        play(me, on=day(number), **values)
    assert kind not in {k for k, step, _ in reached(client) if step == target}
    assert upcoming(client)[kind] == (target, target - 1, 1)

    play(me, on=day(target), **values)

    assert (kind, target, day(target).isoformat()) in reached(client)
    assert upcoming(client)[kind][0] > target


def test_a_doubles_match_that_passes_a_step_reaches_it(
    client: Client, me: Player
) -> None:
    play(me, on=day(1))
    # Two opponents each: 9 after the fourth of these, 11 after the fifth.
    for number in range(2, 7):
        play(me, doubles=True, on=day(number))

    assert ("opponents", 10, "2026-06-06") in reached(client)
    assert upcoming(client)["opponents"] == (25, 11, 14)


def test_a_repeated_partner_or_opponent_counts_once(client: Client, me: Player) -> None:
    partner = PlayerFactory.create()
    rivals = [PlayerFactory.create(), PlayerFactory.create()]
    for _ in range(3):
        play(me, partner=partner, opponents=rivals)

    found = upcoming(client)
    assert (found["partners"][1], found["opponents"][1]) == (1, 2)


def test_a_player_can_be_a_partner_and_an_opponent(client: Client, me: Player) -> None:
    friend = PlayerFactory.create()
    play(me, partner=friend)
    play(me, opponents=[friend])

    found = upcoming(client)
    assert (found["partners"][1], found["opponents"][1]) == (1, 3)


def test_singles_and_doubles_count_together(client: Client, me: Player) -> None:
    for number in range(1, 11):
        play(me, doubles=number % 2 == 0, on=day(number))

    assert ("matches", 10, "2026-06-10") in reached(client)
    assert ("win_streak", 10, "2026-06-10") in reached(client)


# Runs of wins


@pytest.mark.parametrize("ending", [LOST, EVEN])
def test_a_match_that_is_not_a_win_ends_the_run(
    client: Client, me: Player, ending: tuple[tuple[int, int], ...]
) -> None:
    for number, games in enumerate((WON, WON, ending, WON), start=1):
        play(me, games=games, on=day(number))

    assert "win_streak" not in {kind for kind, _, _ in reached(client)}
    assert upcoming(client)["win_streak"] == (3, 1, 2)


def test_a_run_that_was_reached_stays_after_a_loss(client: Client, me: Player) -> None:
    for number, games in enumerate((WON, WON, WON, WON, LOST), start=1):
        play(me, games=games, on=day(number))

    assert ("win_streak", 3, "2026-06-03") in reached(client)
    # The run of 4 is over, so the next one starts from 0.
    assert upcoming(client)["win_streak"] == (5, 0, 5)


def test_a_second_run_does_not_reach_the_step_again(client: Client, me: Player) -> None:
    for number, games in enumerate((WON, WON, WON, LOST, WON, WON, WON), start=1):
        play(me, games=games, on=day(number))

    runs = [entry for entry in reached(client) if entry[0] == "win_streak"]
    assert runs == [("win_streak", 3, "2026-06-03")]


# Order and dates


def test_the_date_goes_by_the_order_played_not_recorded(
    client: Client, me: Player
) -> None:
    for number in reversed(range(1, 12)):
        play(me, on=day(number))

    assert ("matches", 10, "2026-06-10") in reached(client)
    assert ("matches", 1, "2026-06-01") in reached(client)


def test_a_run_within_a_day_goes_by_the_sequence(client: Client, me: Player) -> None:
    # Recorded, the loss is first. Played, it is last.
    play(me, games=LOST, sequence=4)
    for sequence in (1, 2, 3):
        play(me, sequence=sequence)

    assert ("win_streak", 3, "2026-06-01") in reached(client)
    assert upcoming(client)["win_streak"] == (5, 0, 5)


def test_the_newest_is_first_and_one_match_goes_by_kind(
    client: Client, me: Player
) -> None:
    # The tenth match is also the third win in a row and the tenth opponent.
    for number in range(1, 11):
        play(me, games=WON if number > 7 else LOST, on=day(number))

    assert reached(client) == [
        ("matches", 10, "2026-06-10"),
        ("win_streak", 3, "2026-06-10"),
        ("opponents", 10, "2026-06-10"),
        ("matches", 1, "2026-06-01"),
    ]


def test_a_kind_with_every_step_reached_has_no_next_one(
    client: Client, me: Player, monkeypatch: pytest.MonkeyPatch
) -> None:
    steps = {**MILESTONE_STEPS, MilestoneKind.MATCHES: (1, 2)}
    monkeypatch.setattr(service, "MILESTONE_STEPS", steps)
    play(me)
    assert upcoming(client)["matches"] == (2, 1, 1)

    play(me)

    assert set(upcoming(client)) == {"win_streak", "partners", "opponents"}


# Counted matches only


def test_voiding_a_match_removes_the_milestone_that_rested_on_it(
    client: Client, me: Player
) -> None:
    played = [play(me, on=day(number)) for number in range(1, 4)]
    assert ("win_streak", 3, "2026-06-03") in reached(client)

    raw_update(played[1], status=MatchStatus.VOIDED)

    assert reached(client) == [("matches", 1, "2026-06-01")]
    assert upcoming(client)["win_streak"] == (3, 2, 1)


def test_voiding_a_match_moves_the_date_to_the_match_that_now_reaches_it(
    client: Client, me: Player
) -> None:
    played = [play(me, on=day(number)) for number in range(1, 12)]
    assert ("matches", 10, "2026-06-10") in reached(client)

    raw_update(played[0], status=MatchStatus.VOIDED)

    assert ("matches", 10, "2026-06-11") in reached(client)
    assert ("matches", 1, "2026-06-02") in reached(client)


@pytest.mark.parametrize(
    "status", [MatchStatus.PENDING, MatchStatus.DISPUTED, MatchStatus.VOIDED]
)
def test_a_match_that_is_not_confirmed_is_left_out(
    client: Client, me: Player, status: MatchStatus
) -> None:
    play(me, doubles=True, status=status)

    assert ask(client) == EMPTY


def test_a_held_match_is_left_out(client: Client, me: Player) -> None:
    earlier, later = play(me), play(me)
    MatchFlag.objects.create(
        match=later, reason=FlagReason.POSSIBLE_DUPLICATE, duplicate_of=earlier
    )

    assert ask(client) == EMPTY


def test_only_the_accounts_own_matches_count(client: Client) -> None:
    play(PlayerFactory.create())

    assert ask(client) == EMPTY


def test_an_account_with_no_match_gets_the_empty_answer(client: Client) -> None:
    assert ask(client) == EMPTY


def test_an_account_with_no_player_gets_the_empty_answer() -> None:
    assert ask(signed_in(UserFactory.create())) == EMPTY


def test_a_match_only_the_second_query_finds_is_skipped(
    me: Player, monkeypatch: pytest.MonkeyPatch
) -> None:
    """As when a match is confirmed between the two queries."""
    play(me)
    known = own_matches(me.account, Q())
    play(me, on=day(2))
    monkeypatch.setattr(service, "own_matches", lambda *_: known)

    found = {m.kind: m.count for m in milestones(me.account).upcoming}

    assert (found[MilestoneKind.MATCHES], found[MilestoneKind.OPPONENTS]) == (1, 1)


# What the answer holds


def test_no_other_player_and_no_match_is_named(client: Client, me: Player) -> None:
    matches = [play(me, doubles=True, on=day(number)) for number in range(1, 6)]

    response = client.get(PATH)

    body = response.json()
    assert {m["kind"] for m in body["reached"]} == set(MilestoneKind)
    assert set(body) == set(EMPTY)
    assert {key for m in body["reached"] for key in m} == {
        "kind",
        "target",
        "reached_on",
    }
    assert {key for m in body["upcoming"] for key in m} == {
        "kind",
        "target",
        "count",
        "needed",
    }
    text = response.content.decode()
    for match in matches:
        assert match.public_code not in text
        for one in match.participants.select_related("player"):
            assert one.player.public_code not in text
            assert one.player.display_name not in text


# Queries


def test_the_service_takes_two_queries_however_many_matches(
    me: Player, django_assert_num_queries: "DjangoAssertNumQueries"
) -> None:
    play(me, doubles=True)
    with django_assert_num_queries(2):
        assert len(milestones(me.account).reached) == 1

    for number in range(2, 8):
        play(me, doubles=True, on=day(number))
    with django_assert_num_queries(2):
        assert len(milestones(me.account).reached) == 5


def test_no_match_takes_one_query(
    me: Player, django_assert_num_queries: "DjangoAssertNumQueries"
) -> None:
    with django_assert_num_queries(1):
        assert milestones(me.account).reached == []


def test_the_request_queries_do_not_grow_and_read_no_rating(
    client: Client, me: Player
) -> None:
    play(me, doubles=True)
    ask(client)
    with CaptureQueriesContext(connection) as one:
        ask(client)
    for number in range(2, 8):
        play(me, doubles=True, on=day(number))
    with CaptureQueriesContext(connection) as seven:
        ask(client)

    assert len(seven) == len(one)
    assert not any("ratings_" in query["sql"] for query in seven.captured_queries)


# Who may ask


def test_an_answer_is_not_stored(client: Client) -> None:
    response = client.get(PATH)

    assert response.status_code == 200
    assert "no-store" in response["Cache-Control"]


def test_a_signed_out_request_gets_401() -> None:
    assert Client().get(PATH).status_code == 401


def test_an_inactive_account_gets_401(client: Client, me: Player) -> None:
    assert client.get(PATH).status_code == 200
    me.account.is_active = False
    me.account.save(update_fields=["is_active"])

    assert client.get(PATH).status_code == 401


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
