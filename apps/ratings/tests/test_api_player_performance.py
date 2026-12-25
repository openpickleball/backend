"""A player's results against what their rating predicted (issue #55).

``GET /api/v1/players/{code}/stats/performance`` lists the signed-in
player's own counted matches in singles or doubles, each with the share of
points the engine expected and the share it rated their team on, as
``MatchUpdate`` stores them (ADR 0162). Anyone else's code gets the 404 of
an unknown one. A counted match with nothing to compare, or with a player
whose rating the viewer may not see, is only counted. Made-up data only.
"""

import secrets
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from django.core.cache import cache
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from oauth2_provider.models import get_access_token_model, set_token_value
from pytest_django import DjangoAssertNumQueries

from apps.accounts.deletion import delete_account
from apps.accounts.tests.factories import UserFactory
from apps.matches.models import (
    FlagReason,
    Match,
    MatchFlag,
    MatchFormat,
    MatchParticipant,
    MatchStatus,
    RatingFormat,
    Team,
)
from apps.matches.tests.factories import raw_update, void_for_test
from apps.partners.scopes import Scope
from apps.partners.tests.factories import approved_application
from apps.players.models import GenderDivision, Player
from apps.players.tests.factories import PlayerFactory
from apps.public_ids.codes import CodeType, generate
from apps.ratings.engine_adapter import counted_engine_matches, run_replay
from apps.ratings.models import MatchUpdate, RatingReplay
from apps.ratings.performance import PERFORMANCE_MINIMUM, player_performance
from apps.ratings.services import recompute_ratings, update_ratings_for_match
from apps.ratings.tests.builders import saved_match, varied_ledger
from apps.ratings.tests.factories import make_replay

pytestmark = pytest.mark.django_db

NOW = datetime(2026, 6, 15, 12, 0, tzinfo=UTC)
DAY = date(2026, 6, 1)
ONE_DAY = timedelta(days=1)
NOT_FOUND = {"code": "not_found", "message": "Not found.", "errors": []}


@pytest.fixture(autouse=True)
def _frozen_clock_and_clear_cache(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    # The throttles' counters live in the cache.
    cache.clear()
    monkeypatch.setattr("apps.matches.services.timezone.now", lambda: NOW)
    yield
    cache.clear()


@pytest.fixture
def me() -> Player:
    return PlayerFactory.create(gender_division=GenderDivision.MENS)


@pytest.fixture
def replay() -> RatingReplay:
    return make_replay()


@pytest.fixture
def client(me: Player) -> Client:
    return signed_in(me.account)


def signed_in(account: Any) -> Client:
    client = Client()
    client.force_login(account)
    return client


def ask(client: Client, player: Player | str, **params: Any) -> Any:
    code = player if isinstance(player, str) else player.public_code
    return client.get(f"/api/v1/players/{code}/stats/performance", params)


def body(response: Any) -> Any:
    assert response.status_code == 200, response.content
    return response.json()


def singles(
    me: Player,
    *,
    on: date = DAY,
    team: Team = Team.A,
    other: Player | None = None,
    **values: Any,
) -> Match:
    """A singles match with ``me`` on ``team``."""
    rival = PlayerFactory.create() if other is None else other
    players = {Team.A: [me], Team.B: [rival]}
    if team == Team.B:
        players = {Team.A: [rival], Team.B: [me]}
    match, _ = saved_match(
        match_format=MatchFormat.SINGLES, players=players, played_on=on, **values
    )
    return match


def reported(
    match: Match,
    expected_a: float,
    actual_a: float,
    replay: RatingReplay | None,
    rating_format: str = RatingFormat.SINGLES,
) -> None:
    """Store what the engine reported for ``match``, with chosen shares."""
    MatchUpdate(
        match=match,
        replay=replay,
        rating_format=rating_format,
        expected_a=expected_a,
        actual_a=actual_a,
        win_probability_a=0.5,
        players={},
    ).save()


# The comparison


def test_the_answer_lists_each_match_oldest_first(
    client: Client, me: Player, replay: RatingReplay
) -> None:
    later = singles(me, on=DAY + ONE_DAY)
    reported(later, 0.5, 0.25, replay)
    earlier = singles(me)
    reported(earlier, 0.5, 0.75, replay)

    response = ask(client, me, format="singles")

    assert body(response) == {
        "code": me.public_code,
        "format": "singles",
        "start_date": "2025-06-16",
        "end_date": "2026-06-16",
        "matches": [
            {
                "code": earlier.public_code,
                "played_on": "2026-06-01",
                "expected_share": 0.5,
                "actual_share": 0.75,
                "difference": 0.25,
                "provisional": False,
            },
            {
                "code": later.public_code,
                "played_on": "2026-06-02",
                "expected_share": 0.5,
                "actual_share": 0.25,
                "difference": -0.25,
                "provisional": False,
            },
        ],
        "matches_compared": 2,
        "matches_left_out": 0,
        "minimum": 5,
        "needed": 3,
        "average_difference": None,
        "demonstration": True,
    }
    assert "no-store" in response["Cache-Control"]


def test_a_player_on_team_b_gets_their_own_side(
    client: Client, me: Player, replay: RatingReplay
) -> None:
    reported(singles(me, team=Team.B), 0.75, 0.5, replay)

    [match] = body(ask(client, me, format="singles"))["matches"]

    assert match["expected_share"] == 0.25
    assert match["actual_share"] == 0.5
    assert match["difference"] == 0.25


def test_matches_of_one_day_follow_the_ledgers_order_of_play(
    client: Client, me: Player, replay: RatingReplay
) -> None:
    at_noon = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    timed = singles(me, played_at=at_noon, played_at_utc_offset=0)
    second = singles(me, sequence=2)
    first = singles(me, sequence=1)
    for match in (timed, second, first):
        reported(match, 0.5, 0.5, replay)

    listed = body(ask(client, me, format="singles"))["matches"]

    assert [match["code"] for match in listed] == [
        first.public_code,
        second.public_code,
        timed.public_code,
    ]


def test_the_average_needs_five_matches(
    client: Client, me: Player, replay: RatingReplay
) -> None:
    assert PERFORMANCE_MINIMUM == 5
    for number in range(4):
        reported(singles(me, on=DAY + number * ONE_DAY), 0.5, 0.75, replay)
    found = body(ask(client, me, format="singles"))
    assert (found["matches_compared"], found["needed"]) == (4, 1)
    assert found["average_difference"] is None

    reported(singles(me, on=DAY + 4 * ONE_DAY), 0.5, 0.25, replay)

    found = body(ask(client, me, format="singles"))
    assert (found["matches_compared"], found["needed"]) == (5, 0)
    assert found["average_difference"] == 0.15


def test_the_values_are_the_engines(client: Client) -> None:
    ledger = varied_ledger()
    recompute_ratings()
    updates = {
        update.match_code: update
        for update in run_replay(counted_engine_matches(), NOW.date()).updates
        if update.rating_format == "doubles"
    }
    # Two mixed doubles, one men's, and one open doubles match.
    assert len(updates) == 4
    # The gender division is encrypted, so it cannot be filtered on.
    [player] = [
        participant.player
        for participant in ledger[0].participants.select_related("player__account")
        if participant.team == Team.A
        and participant.player.gender_division == GenderDivision.MENS
    ]

    response = ask(signed_in(player.account), player, format="doubles")

    listed = body(response)["matches"]
    assert [match["code"] for match in listed] == list(updates)
    teams = dict(
        MatchParticipant.objects.filter(player=player).values_list(
            "match__public_code", "team"
        )
    )
    assert set(teams.values()) == {Team.A, Team.B}
    for match in listed:
        update = updates[match["code"]]
        on_a = teams[match["code"]] == Team.A
        assert match["expected_share"] == (
            update.expected_a if on_a else 1 - update.expected_a
        )
        assert match["actual_share"] == (
            update.actual_a if on_a else 1 - update.actual_a
        )


def test_a_category_match_uses_its_overall_doubles_row_and_names_no_category(
    client: Client, me: Player, replay: RatingReplay
) -> None:
    match, _ = saved_match(
        players={
            Team.A: [me, PlayerFactory.create(gender_division=GenderDivision.WOMENS)],
            Team.B: [
                PlayerFactory.create(gender_division=GenderDivision.MENS),
                PlayerFactory.create(gender_division=GenderDivision.WOMENS),
            ],
        },
        played_on=DAY,
    )
    assert match.rating_format == RatingFormat.MIXED_DOUBLES
    reported(match, 0.1, 0.1, replay, RatingFormat.MIXED_DOUBLES)
    found = body(ask(client, me, format="doubles"))
    assert (found["matches"], found["matches_left_out"]) == ([], 1)

    reported(match, 0.5, 0.75, replay, RatingFormat.DOUBLES)

    response = ask(client, me, format="doubles")
    [listed] = body(response)["matches"]
    assert (listed["expected_share"], listed["actual_share"]) == (0.5, 0.75)
    assert body(response)["matches_left_out"] == 0
    assert "mixed" not in response.content.decode()


def test_singles_and_doubles_are_apart(
    client: Client, me: Player, replay: RatingReplay
) -> None:
    reported(singles(me), 0.5, 0.5, replay)

    found = body(ask(client, me, format="doubles"))

    assert (found["matches"], found["matches_left_out"]) == ([], 0)


# Live rows, voids, and the time before a replay


def test_a_live_updates_match_is_provisional_until_a_replay(
    client: Client, me: Player
) -> None:
    match = singles(me, confirm=[(Team.A, 0), (Team.B, 0)])
    found = body(ask(client, me, format="singles"))
    assert (found["matches"], found["matches_left_out"]) == ([], 1)

    update_ratings_for_match(match.pk)
    [listed] = body(ask(client, me, format="singles"))["matches"]
    assert listed["provisional"] is True

    recompute_ratings()
    [replayed] = body(ask(client, me, format="singles"))["matches"]
    assert replayed == {**listed, "provisional": False}


def test_before_the_first_replay_every_match_is_only_counted(
    client: Client, me: Player
) -> None:
    for _ in range(6):
        singles(me)

    found = body(ask(client, me, format="singles"))

    assert found["matches"] == []
    assert found["matches_compared"] == 0
    assert found["matches_left_out"] == 6
    assert found["needed"] == 5
    assert found["average_difference"] is None


@pytest.mark.parametrize(
    "status", [MatchStatus.PENDING, MatchStatus.DISPUTED, MatchStatus.VOIDED]
)
def test_a_match_that_does_not_count_is_nowhere(
    client: Client, me: Player, replay: RatingReplay, status: MatchStatus
) -> None:
    match = singles(me)
    reported(match, 0.5, 0.5, replay)
    raw_update(match, status=status)

    found = body(ask(client, me, format="singles"))

    assert (found["matches"], found["matches_left_out"]) == ([], 0)


def test_a_held_match_is_nowhere(
    client: Client, me: Player, replay: RatingReplay
) -> None:
    match = singles(me)
    reported(match, 0.5, 0.5, replay)
    MatchFlag.objects.create(
        match=match, reason=FlagReason.POSSIBLE_DUPLICATE, duplicate_of=singles(me)
    )

    found = body(ask(client, me, format="singles"))

    assert match.public_code not in {listed["code"] for listed in found["matches"]}
    assert found["matches"] == []


def test_a_voided_match_is_gone_at_once_and_after_the_replay(
    client: Client, me: Player
) -> None:
    kept = singles(me, confirm=[(Team.A, 0), (Team.B, 0)])
    voided = singles(me, on=DAY + ONE_DAY, confirm=[(Team.A, 0), (Team.B, 0)])
    recompute_ratings()
    assert body(ask(client, me, format="singles"))["matches_compared"] == 2

    void_for_test(voided)
    for replayed in (False, True):
        if replayed:
            recompute_ratings()
        found = body(ask(client, me, format="singles"))
        assert [match["code"] for match in found["matches"]] == [kept.public_code]
        assert found["matches_left_out"] == 0


# Players whose rating the viewer may not see


@pytest.mark.parametrize("who", ["partner", "opponent"])
def test_a_match_with_an_inactive_player_is_only_counted(
    client: Client, me: Player, replay: RatingReplay, who: str
) -> None:
    partner, opponent, fourth = (PlayerFactory.create() for _ in range(3))
    match, _ = saved_match(
        players={Team.A: [me, partner], Team.B: [opponent, fourth]}, played_on=DAY
    )
    reported(match, 0.5, 0.75, replay, RatingFormat.DOUBLES)
    assert body(ask(client, me, format="doubles"))["matches_compared"] == 1

    account = (partner if who == "partner" else opponent).account
    account.is_active = False
    account.save(update_fields=["is_active"])

    found = body(ask(client, me, format="doubles"))
    assert found["matches"] == []
    assert (found["matches_compared"], found["matches_left_out"]) == (0, 1)


def test_a_deleted_opponents_match_is_only_counted(
    client: Client, me: Player, replay: RatingReplay
) -> None:
    rival: Player = PlayerFactory.create()
    match = singles(me, other=rival)
    reported(match, 0.5, 0.75, replay)

    delete_account(rival.account, actor=rival.account)

    found = body(ask(client, me, format="singles"))
    assert (found["matches"], found["matches_left_out"]) == ([], 1)
    assert MatchUpdate.objects.filter(match=match).exists()


# The dates


def test_both_ends_of_the_range_are_included(
    client: Client, me: Player, replay: RatingReplay
) -> None:
    for offset in range(-2, 3):
        reported(singles(me, on=DAY + offset * ONE_DAY), 0.5, 0.5, replay)

    found = body(
        ask(
            client,
            me,
            format="singles",
            start_date="2026-05-31",
            end_date="2026-06-02",
        )
    )

    assert [match["played_on"] for match in found["matches"]] == [
        "2026-05-31",
        "2026-06-01",
        "2026-06-02",
    ]
    assert (found["start_date"], found["end_date"]) == ("2026-05-31", "2026-06-02")


@pytest.mark.parametrize(
    ("params", "field", "code"),
    [
        (
            {"start_date": "2024-01-01", "end_date": "2025-01-01"},
            "query.start_date",
            "range_too_long",
        ),
        (
            {"start_date": "2026-06-02", "end_date": "2026-06-01"},
            "query.end_date",
            "end_before_start",
        ),
    ],
)
def test_a_bad_range_is_refused(
    client: Client, me: Player, params: dict[str, str], field: str, code: str
) -> None:
    response = ask(client, me, format="singles", **params)

    assert response.status_code == 422
    [error] = response.json()["errors"]
    assert (error["field"], error["code"]) == (field, code)
    assert "no-store" in response["Cache-Control"]


@pytest.mark.parametrize(
    "params", [{}, *({"format": name} for name in ("mixed_doubles", "doubles_men"))]
)
def test_only_singles_or_doubles_may_be_asked_for(
    client: Client, me: Player, params: dict[str, str]
) -> None:
    response = ask(client, me, **params)

    assert response.status_code == 422
    assert [error["field"] for error in response.json()["errors"]] == ["query.format"]


# Who may ask


def test_only_the_players_own_code_is_answered(client: Client, me: Player) -> None:
    other: Player = PlayerFactory.create()
    singles(me, other=other)

    for code in (other.public_code, generate(CodeType.PLAYER), "not-a-code"):
        response = ask(client, str(code), format="singles")
        assert response.status_code == 404, code
        assert response.json() == NOT_FOUND, code


def test_another_players_code_and_a_bad_range_get_the_404(client: Client) -> None:
    other: Player = PlayerFactory.create()

    for code in (other.public_code, generate(CodeType.PLAYER)):
        response = ask(
            client,
            str(code),
            format="singles",
            start_date="2026-06-02",
            end_date="2026-06-01",
        )
        assert response.status_code == 404
        assert response.json() == NOT_FOUND


def test_an_account_with_no_player_gets_404(me: Player) -> None:
    response = ask(signed_in(UserFactory.create()), me, format="singles")

    assert response.status_code == 404
    assert response.json() == NOT_FOUND


def test_a_signed_out_request_gets_401(me: Player) -> None:
    response = ask(Client(), me, format="singles")

    assert response.status_code == 401
    assert response.json()["code"] == "unauthorized"


def test_a_partner_token_gets_401(me: Player) -> None:
    raw = secrets.token_urlsafe(32)
    token = get_access_token_model()(
        application=approved_application(),
        scope=" ".join(Scope),
        expires=timezone.now() + timedelta(hours=1),
    )
    set_token_value(token, raw)
    token.save()

    response = Client().get(
        f"/api/v1/players/{me.public_code}/stats/performance?format=singles",
        headers={"Authorization": f"Bearer {raw}"},
    )

    assert response.status_code == 401


# Queries


def test_the_service_takes_one_query(
    me: Player, replay: RatingReplay, django_assert_num_queries: DjangoAssertNumQueries
) -> None:
    for number in range(3):
        reported(singles(me, on=DAY + number * ONE_DAY), 0.5, 0.5, replay)

    with django_assert_num_queries(1):
        found = player_performance(
            me, me.account, MatchFormat.SINGLES, DAY, DAY + 5 * ONE_DAY
        )

    assert len(found.matches) == 3


def test_the_requests_queries_do_not_grow_with_matches(
    client: Client, me: Player, replay: RatingReplay
) -> None:
    reported(singles(me), 0.5, 0.5, replay)
    ask(client, me, format="singles")
    with CaptureQueriesContext(connection) as one:
        assert body(ask(client, me, format="singles"))["matches_compared"] == 1

    for number in range(1, 6):
        reported(singles(me, on=DAY + number * ONE_DAY), 0.5, 0.5, replay)
    with CaptureQueriesContext(connection) as many:
        assert body(ask(client, me, format="singles"))["matches_compared"] == 6

    assert len(many) == len(one)
