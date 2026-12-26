"""The match map at /api/v1/me/insights/match-map (#786).

Each of a signed-in Account's own matches in one format with the opposing
team's rating and the player's own at the time, from the values the engine
stored for it (``ratings.MatchUpdate``, ADR 0162), never a current rating.
A match with a player whose rating is hidden shows nowhere and is only
counted as left out. Made-up data only.
"""

import json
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

from apps.accounts.deletion import delete_account
from apps.accounts.tests.factories import UserFactory
from apps.insights.match_map import MATCH_MAP_LIMIT, MATCH_MAP_MINIMUM, match_map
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
from apps.ratings.engine_adapter import counted_engine_matches, run_replay
from apps.ratings.models import MatchUpdate, RatingReplay
from apps.ratings.services import recompute_ratings, update_ratings_for_match
from apps.ratings.tests.builders import saved_match, varied_ledger
from apps.ratings.tests.factories import make_replay, make_state
from config.api import api

if TYPE_CHECKING:
    from pytest_django import DjangoAssertNumQueries

pytestmark = pytest.mark.django_db

PATH = "/api/v1/me/insights/match-map"
NOW = datetime(2026, 6, 15, 12, 0, tzinfo=UTC)
DAY = date(2026, 6, 1)
# As (the player's team, the other team).
WON = ((11, 5), (11, 7))
LOST = ((5, 11), (7, 11))
EVEN = ((11, 5), (5, 11))
# A player's (rating before the match, reliability after it), in the order of
# play()'s people: me, then the partner in doubles, then the opponents.
SINGLES_VALUES = ((3.5, 70.0), (4.0, 60.0))
DOUBLES_VALUES = ((3.0, 80.0), (4.5, 40.0), (3.5, 60.0), (4.25, 30.0))


def empty(match_format: str = "singles", left_out: int = 0) -> dict[str, Any]:
    return {
        "format": match_format,
        "state": "empty",
        "minimum": 5,
        "needed": 5,
        "matches_compared": 0,
        "matches_left_out": left_out,
        "older_matches_count": 0,
        "matches": [],
        "demonstration": True,
    }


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
def replay() -> RatingReplay:
    return make_replay()


@pytest.fixture
def client(me: Player) -> Client:
    return signed_in(me.account)


def signed_in(account: Any) -> Client:
    client = Client()
    client.force_login(account)
    return client


def ask(client: Client, match_format: str = "singles") -> dict[str, Any]:
    response = client.get(PATH, {"format": match_format})
    assert response.status_code == 200, response.content
    body: dict[str, Any] = response.json()
    return body


def day(number: int) -> date:
    """The ``number``th day of play, from 1."""
    return DAY + timedelta(days=number - 1)


def play(
    me: Player,
    *,
    values: Sequence[tuple[float, float]] | None = None,
    games: Sequence[tuple[int, int]] = WON,
    team: Team = Team.A,
    on: date = DAY,
    replay: RatingReplay | None = None,
    others: Sequence[Player] | None = None,
    store: bool = True,
    **extra: Any,
) -> Match:
    """A match of ``me`` on ``team``, with what the engine stored for it.

    Singles, or doubles with three ``others`` (partner first). ``games``
    are from the player's side.
    """
    people = [me, *(others if others is not None else [PlayerFactory.create()])]
    doubles = len(people) == 4
    size = 2 if doubles else 1
    other = Team.B if team == Team.A else Team.A
    on_a = team == Team.A
    match, _ = saved_match(
        match_format=MatchFormat.DOUBLES if doubles else MatchFormat.SINGLES,
        players={team: people[:size], other: people[size:]},
        games=games if on_a else [(b, a) for a, b in games],
        played_on=on,
        **extra,
    )
    if store:
        chosen = values or (DOUBLES_VALUES if doubles else SINGLES_VALUES)
        store_values(
            match,
            RatingFormat.DOUBLES if doubles else RatingFormat.SINGLES,
            {
                player.public_code: value
                for player, value in zip(people, chosen, strict=True)
            },
            replay,
        )
    return match


def store_values(
    match: Match,
    rating_format: str,
    values: dict[str, tuple[float, float]],
    replay: RatingReplay | None = None,
) -> None:
    MatchUpdate(
        match=match,
        replay=replay,
        rating_format=rating_format,
        expected_a=0.5,
        actual_a=0.5,
        win_probability_a=0.5,
        players={
            code: {
                "rating_before": rating,
                # Never shown: a mix-up with the rating before would show.
                "rating_after": rating + 0.125,
                "delta": 0.125,
                "reliability_after": reliability,
            }
            for code, (rating, reliability) in values.items()
        },
    ).save()


def play_days(me: Player, first: int, last: int, **values: Any) -> list[str]:
    """One match on each day from ``first`` to ``last``, and their codes."""
    return [
        play(me, on=day(number), **values).public_code
        for number in range(first, last + 1)
    ]


def codes(body: dict[str, Any]) -> list[str]:
    return [match["code"] for match in body["matches"]]


def counts(body: dict[str, Any]) -> tuple[int, int, int, int]:
    """Listed, compared, left out, and older."""
    return (
        len(body["matches"]),
        body["matches_compared"],
        body["matches_left_out"],
        body["older_matches_count"],
    )


def deactivate(player: Player) -> None:
    player.account.is_active = False
    player.account.save(update_fields=["is_active"])


@pytest.fixture
def limit_of_six(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("apps.insights.match_map.MATCH_MAP_LIMIT", 6)


# The operation


def test_the_operation_is_get_my_match_map() -> None:
    operation = api.get_openapi_schema()["paths"][PATH]["get"]

    assert operation["operationId"] == "get_my_match_map"
    assert [
        (parameter["name"], parameter["required"])
        for parameter in operation["parameters"]
    ] == [("format", True)]


def test_the_minimum_and_the_limit_are_these() -> None:
    assert (MATCH_MAP_MINIMUM, MATCH_MAP_LIMIT) == (5, 200)


def test_the_whole_answer_in_singles(
    client: Client, me: Player, replay: RatingReplay
) -> None:
    rival: Player = PlayerFactory.create()
    found = [
        play(
            me,
            others=[rival],
            on=day(number),
            team=team,
            games=games,
            replay=stored_by,
            values=((3.0 + number / 8, 50.0 + number), (4.0 - number / 8, 90.0)),
        ).public_code
        for number, team, games, stored_by in (
            (1, Team.A, WON, replay),
            (2, Team.B, WON, replay),
            (3, Team.A, LOST, replay),
            (4, Team.B, LOST, replay),
            (5, Team.A, EVEN, None),
        )
    ]
    play(me, others=[rival], on=day(6), store=False)

    response = client.get(PATH, {"format": "singles"})

    assert response.status_code == 200
    assert "no-store" in response["Cache-Control"]
    assert response.json() == {
        "format": "singles",
        "state": "ready",
        "minimum": 5,
        "needed": 0,
        "matches_compared": 5,
        "matches_left_out": 1,
        "older_matches_count": 0,
        "matches": [
            {
                "code": code,
                "played_on": played_on,
                "result": result,
                "opponent_rating": opponent,
                "opponent_reliability": 90.0,
                "own_rating": own,
                "own_reliability": reliability,
                "provisional": provisional,
            }
            for code, (
                played_on,
                result,
                opponent,
                own,
                reliability,
                provisional,
            ) in zip(
                found,
                [
                    ("2026-06-01", "win", 3.875, 3.125, 51.0, False),
                    ("2026-06-02", "win", 3.75, 3.25, 52.0, False),
                    ("2026-06-03", "loss", 3.625, 3.375, 53.0, False),
                    ("2026-06-04", "loss", 3.5, 3.5, 54.0, False),
                    ("2026-06-05", "neither", 3.375, 3.625, 55.0, True),
                ],
                strict=True,
            )
        ],
        "demonstration": True,
    }
    assert rival.public_code not in response.content.decode()


@pytest.mark.parametrize("team", list(Team))
def test_the_whole_answer_in_doubles(
    client: Client, me: Player, replay: RatingReplay, team: Team
) -> None:
    """The opponents' mean, and the player's own values, not the team's mean."""
    others = [PlayerFactory.create() for _ in range(3)]
    found = play_days(me, 1, 5, others=others, team=team, replay=replay)

    response = client.get(PATH, {"format": "doubles"})

    assert response.json() == {
        "format": "doubles",
        "state": "ready",
        "minimum": 5,
        "needed": 0,
        "matches_compared": 5,
        "matches_left_out": 0,
        "older_matches_count": 0,
        "matches": [
            {
                "code": code,
                "played_on": f"2026-06-0{number}",
                "result": "win",
                "opponent_rating": 3.875,
                "opponent_reliability": 45.0,
                "own_rating": 3.0,
                "own_reliability": 80.0,
                "provisional": False,
            }
            for number, code in enumerate(found, start=1)
        ],
        "demonstration": True,
    }
    text = response.content.decode()
    for player in (me, *others):
        assert player.public_code not in text
        assert player.display_name not in text


# The order, the minimum, and the limit


def test_matches_are_in_the_order_of_play(client: Client, me: Player) -> None:
    """By date, then the start time (none first), then the sequence."""
    late = play(me, on=day(3))
    second, first = (play(me, on=day(1), sequence=number) for number in (2, 1))
    evening, morning = (
        play(
            me,
            on=day(2),
            played_at=datetime(2026, 6, 2, hour, 0, tzinfo=UTC),
            played_at_utc_offset=0,
        )
        for hour in (20, 9)
    )
    untimed = play(me, on=day(2), sequence=9)

    assert codes(ask(client)) == [
        match.public_code for match in (first, second, untimed, morning, evening, late)
    ]


def test_nothing_is_listed_under_five_matches(client: Client, me: Player) -> None:
    listed = play_days(me, 1, 4)
    play(me, on=day(5), store=False)

    assert ask(client) == {
        **empty(left_out=1),
        "state": "sparse",
        "needed": 1,
        "matches_compared": 4,
    }

    listed.append(play(me, on=day(6)).public_code)

    body = ask(client)
    assert (body["state"], body["needed"]) == ("ready", 0)
    assert codes(body) == listed


@pytest.mark.usefixtures("limit_of_six")
def test_the_newest_matches_up_to_the_limit_are_listed(
    client: Client, me: Player
) -> None:
    listed = play_days(me, 1, 6)
    body = ask(client)
    assert codes(body) == listed
    assert counts(body) == (6, 6, 0, 0)

    listed += play_days(me, 7, 7)
    body = ask(client)
    assert codes(body) == listed[1:]
    assert counts(body) == (6, 7, 0, 1)

    # A match recorded late is an older one.
    play_days(me, -1, -1)
    body = ask(client)
    assert codes(body) == listed[1:]
    assert counts(body) == (6, 8, 0, 2)


@pytest.mark.usefixtures("limit_of_six")
def test_the_counts_are_over_every_match_and_not_the_listed_ones(
    client: Client, me: Player
) -> None:
    """Hidden matches and ones with no row, among the old and the new."""
    hidden: Player = PlayerFactory.create()
    play(me, on=day(1), others=[hidden])
    play(me, on=day(2), store=False)
    listed = play_days(me, 3, 6)
    play(me, on=day(7), others=[hidden])
    play(me, on=day(8), store=False)
    listed += play_days(me, 9, 12)
    play(me, on=day(13), others=[hidden])
    play(me, on=day(14), store=False)
    deactivate(hidden)

    body = ask(client)

    assert codes(body) == listed[-6:]
    assert counts(body) == (6, 8, 6, 2)
    assert (body["state"], body["needed"]) == ("ready", 0)


@pytest.mark.usefixtures("limit_of_six")
def test_the_state_never_goes_by_the_matches_left_out(
    client: Client, me: Player
) -> None:
    play_days(me, 1, 4)
    for number in range(5, 13):
        play(me, on=day(number), store=False)

    body = ask(client)

    assert (body["state"], body["needed"]) == ("sparse", 1)
    assert counts(body) == (0, 4, 8, 0)


# Doubles


def test_a_category_is_neither_read_nor_named(client: Client, me: Player) -> None:
    Player.objects.filter(pk=me.pk).update(gender_division=GenderDivision.MENS)
    others = [
        PlayerFactory.create(gender_division=division)
        for division in (
            GenderDivision.WOMENS,
            GenderDivision.MENS,
            GenderDivision.WOMENS,
        )
    ]
    for number in range(1, 6):
        match = play(
            me,
            others=others,
            on=day(number),
            rating_format=RatingFormat.MIXED_DOUBLES,
        )
        store_values(
            match,
            RatingFormat.MIXED_DOUBLES,
            {player.public_code: (6.0, 10.0) for player in (me, *others)},
        )

    response = client.get(PATH, {"format": "doubles"})

    body = response.json()
    assert counts(body) == (5, 5, 0, 0)
    assert {
        (match["opponent_rating"], match["own_rating"]) for match in body["matches"]
    } == {(3.875, 3.0)}
    text = response.content.decode().lower()
    for word in ("mixed", "doubles_men", "doubles_women", "gender"):
        assert word not in text


def test_a_match_with_only_its_category_row_is_left_out(
    client: Client, me: Player
) -> None:
    others = [PlayerFactory.create() for _ in range(3)]
    match = play(
        me, others=others, store=False, rating_format=RatingFormat.MIXED_DOUBLES
    )
    store_values(
        match,
        RatingFormat.MIXED_DOUBLES,
        {player.public_code: (6.0, 10.0) for player in (me, *others)},
    )

    assert ask(client, "doubles") == empty("doubles", left_out=1)


def test_singles_and_doubles_are_apart(client: Client, me: Player) -> None:
    play_days(me, 1, 5)

    assert ask(client, "singles")["matches_compared"] == 5
    assert ask(client, "doubles") == empty("doubles")


# Stored values only


def test_a_current_rating_changes_nothing(client: Client, me: Player) -> None:
    rival: Player = PlayerFactory.create()
    play_days(me, 1, 5, others=[rival])
    before = ask(client)
    for player in (me, rival):
        make_state(player, rating_format=RatingFormat.SINGLES, rating=5.75)

    assert ask(client) == before


def test_a_live_updates_values_are_provisional_until_a_replay(
    client: Client, me: Player
) -> None:
    matches = [
        play(me, store=False, on=day(number), confirm=[(Team.A, 0), (Team.B, 0)])
        for number in range(1, 6)
    ]
    assert ask(client) == empty(left_out=5)

    for match in matches:
        update_ratings_for_match(match.pk)
    assert [match["provisional"] for match in ask(client)["matches"]] == [True] * 5

    recompute_ratings()
    assert [match["provisional"] for match in ask(client)["matches"]] == [False] * 5


def test_the_values_are_the_engines(monkeypatch: pytest.MonkeyPatch) -> None:
    # The varied ledger gives nobody five matches in a format.
    monkeypatch.setattr("apps.insights.match_map.MATCH_MAP_MINIMUM", 1)
    varied_ledger()
    recompute_ratings()
    updates = {
        (update.match_code, update.rating_format): update
        for update in run_replay(counted_engine_matches(), NOW.date()).updates
    }
    teams = {
        (row.match.public_code, row.player.public_code): row.team
        for row in MatchParticipant.objects.select_related("match", "player")
    }
    checked = 0
    for player in Player.objects.select_related("account"):
        for match_format in ("singles", "doubles"):
            for shown in ask(signed_in(player.account), match_format)["matches"]:
                code = shown["code"]
                values = updates[code, match_format].players
                own = values[player.public_code]
                theirs = [
                    value
                    for other, value in values.items()
                    if teams[code, other] != teams[code, player.public_code]
                ]
                assert (shown["own_rating"], shown["own_reliability"]) == (
                    own.rating_before,
                    own.reliability_after,
                )
                assert shown["opponent_rating"] == pytest.approx(
                    sum(value.rating_before for value in theirs) / len(theirs)
                )
                assert shown["opponent_reliability"] == pytest.approx(
                    sum(value.reliability_after for value in theirs) / len(theirs)
                )
                checked += 1
    assert checked


# Matches that do not count


@pytest.mark.parametrize(
    "status", [MatchStatus.PENDING, MatchStatus.DISPUTED, MatchStatus.VOIDED]
)
def test_a_match_that_does_not_count_is_nowhere(
    client: Client, me: Player, status: MatchStatus
) -> None:
    raw_update(play(me), status=status)

    assert ask(client) == empty()


def test_a_held_match_is_nowhere(client: Client, me: Player) -> None:
    held = play(me)
    MatchFlag.objects.create(
        match=held,
        reason=FlagReason.POSSIBLE_DUPLICATE,
        duplicate_of=play(PlayerFactory.create()),
    )

    assert ask(client) == empty()


def test_a_voided_match_is_gone_before_and_after_the_replay(
    client: Client, me: Player
) -> None:
    matches = [
        play(me, store=False, on=day(number), confirm=[(Team.A, 0), (Team.B, 0)])
        for number in range(1, 7)
    ]
    recompute_ratings()
    assert counts(ask(client)) == (6, 6, 0, 0)

    void_for_test(matches[2])
    body = ask(client)
    assert counts(body) == (5, 5, 0, 0)
    assert matches[2].public_code not in json.dumps(body)
    recompute_ratings()

    body = ask(client)
    assert counts(body) == (5, 5, 0, 0)
    assert matches[2].public_code not in json.dumps(body)


def test_only_the_accounts_own_matches_count(client: Client) -> None:
    play_days(PlayerFactory.create(), 1, 5)

    assert ask(client) == empty()


# Players whose rating is hidden


@pytest.mark.parametrize("how", ["inactive", "deleted"])
@pytest.mark.parametrize("who", [0, 1, 2])
def test_a_match_with_a_hidden_player_is_only_counted(
    client: Client, me: Player, who: int, how: str
) -> None:
    """The partner, or either opponent. Nothing else in the answer changes."""
    others = [PlayerFactory.create() for _ in range(3)]
    play_days(me, 1, 5, others=[PlayerFactory.create() for _ in range(3)])
    without = ask(client, "doubles")
    shared = play(me, others=others, on=day(3), sequence=1)
    assert shared.public_code in codes(ask(client, "doubles"))

    hidden = others[who]
    if how == "deleted":
        delete_account(hidden.account, actor=hidden.account)
    else:
        deactivate(hidden)

    assert ask(client, "doubles") == {**without, "matches_left_out": 1}


def test_hidden_matches_do_not_count_toward_the_minimum(
    client: Client, me: Player
) -> None:
    rival: Player = PlayerFactory.create()
    play_days(me, 1, 5, others=[rival])
    assert ask(client)["state"] == "ready"

    deactivate(rival)

    assert ask(client) == empty(left_out=5)


# Who may ask, and for what


def test_an_account_with_no_player_gets_the_empty_answer(
    django_assert_num_queries: "DjangoAssertNumQueries",
) -> None:
    account = UserFactory.create()

    assert ask(signed_in(account)) == empty()
    with django_assert_num_queries(1):
        match_map(account, MatchFormat.SINGLES)


@pytest.mark.parametrize(
    "params", [{}, *({"format": name} for name in ("mixed_doubles", "doubles_men"))]
)
def test_only_singles_or_doubles_may_be_asked_for(
    client: Client, params: dict[str, str]
) -> None:
    response = client.get(PATH, params)

    assert response.status_code == 422
    assert [error["field"] for error in response.json()["errors"]] == ["query.format"]


def test_a_signed_out_request_gets_401() -> None:
    assert Client().get(PATH, {"format": "singles"}).status_code == 401


def test_an_inactive_account_gets_401(client: Client, me: Player) -> None:
    ask(client)
    deactivate(me)

    assert client.get(PATH, {"format": "singles"}).status_code == 401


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
        f"{PATH}?format=singles", headers={"Authorization": f"Bearer {raw}"}
    )

    assert response.status_code == 401


# Queries


def test_it_takes_three_queries_and_two_with_nothing_to_list(
    me: Player, django_assert_num_queries: "DjangoAssertNumQueries"
) -> None:
    play_days(me, 1, 4)
    with django_assert_num_queries(2):
        match_map(me.account, MatchFormat.SINGLES)

    play_days(me, 5, 6)
    with django_assert_num_queries(3):
        found = match_map(me.account, MatchFormat.SINGLES)

    assert found.matches_compared == 6


@pytest.mark.usefixtures("limit_of_six")
def test_the_players_are_read_for_the_listed_matches_only(me: Player) -> None:
    found = play_days(me, 1, 9)

    with CaptureQueriesContext(connection) as queries:
        match_map(me.account, MatchFormat.SINGLES)

    players_query = queries[-1]["sql"]
    assert [code for code in found if code in players_query] == found[-6:]


def test_the_requests_queries_do_not_grow_with_matches(
    client: Client, me: Player
) -> None:
    play_days(me, 1, 5)
    ask(client)
    with CaptureQueriesContext(connection) as few:
        assert ask(client)["matches_compared"] == 5

    play_days(me, 6, 12)
    with CaptureQueriesContext(connection) as many:
        assert ask(client)["matches_compared"] == 12

    assert len(many) == len(few)
