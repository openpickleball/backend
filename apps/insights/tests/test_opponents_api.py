"""The opponents met most at /api/v1/me/insights/opponents (#783).

A signed-in Account's own Player only: their record against each of the
opponents they met most, the same numbers as the head-to-head operation
gives. Every opponent whose Account is inactive is merged into one item
that says nothing about any one of them (ADR 0078, ADR 0139). Made-up data
only.
"""

import json
import secrets
from collections.abc import Iterator, Sequence
from datetime import date, timedelta
from typing import TYPE_CHECKING, Any

import pytest
from django.core.cache import cache
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from oauth2_provider.models import get_access_token_model, set_token_value

from apps.accounts.deletion import DELETED_EMAIL_DOMAIN, delete_account
from apps.accounts.tests.factories import UserFactory
from apps.insights.opponents import (
    FREQUENT_OPPONENTS_LIMIT,
    FREQUENT_OPPONENTS_MINIMUM,
    frequent_opponents,
)
from apps.matches.models import (
    FlagReason,
    Match,
    MatchFlag,
    MatchFormat,
    MatchStatus,
    RatingFormat,
    Team,
)
from apps.partners.scopes import Scope
from apps.partners.tests.factories import approved_application
from apps.players.models import Player, Visibility
from apps.players.services import update_privacy
from apps.players.tests.factories import PlayerFactory
from apps.ratings.records import HeadToHead, OpponentRecord, opponent_records
from apps.ratings.records import RecordCounts as Counts
from apps.ratings.tests.builders import saved_match
from config.api import api

if TYPE_CHECKING:
    from pytest_django import DjangoAssertNumQueries

pytestmark = pytest.mark.django_db

PATH = "/api/v1/me/insights/opponents"
DAY = date(2026, 6, 1)
# As (the player's team, the other team).
WON = ((11, 5), (11, 7))
LOST = ((5, 11), (7, 11))
EVEN = ((11, 5), (5, 11))
EMPTY = {"state": "empty", "minimum": 3, "needed": 3, "opponents": []}
DOUBLES_CATEGORIES = (
    RatingFormat.MIXED_DOUBLES,
    RatingFormat.DOUBLES_MEN,
    RatingFormat.DOUBLES_WOMEN,
)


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
    *opponents: Player,
    games: Sequence[tuple[int, int]] = WON,
    partner: Player | None = None,
    team: Team = Team.A,
    on: date = DAY,
    **values: Any,
) -> Match:
    """A match of ``me`` on ``team``, with ``games`` from their side.

    Doubles when there is a partner or two opponents. A missing partner or
    second opponent is a made-up player.
    """
    mine, theirs = [me], list(opponents)
    doubles = partner is not None or len(theirs) == 2
    if doubles:
        mine.append(partner or PlayerFactory.create())
        theirs += [PlayerFactory.create()] * (2 - len(theirs))
    other = Team.B if team == Team.A else Team.A
    match, _ = saved_match(
        match_format=MatchFormat.DOUBLES if doubles else MatchFormat.SINGLES,
        players={team: mine, other: theirs},
        games=games if team == Team.A else [(b, a) for a, b in games],
        played_on=on,
        **values,
    )
    return match


def play_times(me: Player, opponent: Player, times: int, **values: Any) -> None:
    for _ in range(times):
        play(me, opponent, **values)


def deactivate(player: Player) -> None:
    player.account.is_active = False
    player.account.save(update_fields=["is_active"])


def delete(player: Player) -> None:
    delete_account(player.account, actor=player.account)


def ask(client: Client) -> dict[str, Any]:
    response = client.get(PATH)
    assert response.status_code == 200, response.content
    body: dict[str, Any] = response.json()
    return body


def head_to_head(client: Client, me: Player, code: str) -> dict[str, Any]:
    response = client.get(f"/api/v1/players/{me.public_code}/stats/head-to-head/{code}")
    assert response.status_code == 200, response.content
    body: dict[str, Any] = response.json()
    return body


def assert_same_as_head_to_head(
    client: Client, me: Player, body: dict[str, Any]
) -> None:
    for item in body["opponents"]:
        shown = {key: value for key, value in item.items() if key != "last_met_on"}
        assert {"code": me.public_code, **shown} == head_to_head(
            client, me, item["opponent"]["code"]
        )


def record(played: int, wins: int, losses: int) -> dict[str, int]:
    return {"matches_played": played, "wins": wins, "losses": losses}


def codes(body: dict[str, Any]) -> list[str | None]:
    return [item["opponent"]["code"] for item in body["opponents"]]


def test_the_operation_is_get_my_frequent_opponents() -> None:
    operation = api.get_openapi_schema()["paths"][PATH]["get"]

    assert operation["operationId"] == "get_my_frequent_opponents"
    assert not operation.get("parameters")


def test_the_minimum_and_the_limit_are_these() -> None:
    assert (FREQUENT_OPPONENTS_MINIMUM, FREQUENT_OPPONENTS_LIMIT) == (3, 10)


# The records


def test_each_format_is_counted_from_the_players_side(
    client: Client, me: Player
) -> None:
    opponent = PlayerFactory.create()
    play(me, opponent, games=WON, on=day(1))
    play(me, opponent, games=WON, team=Team.B, on=day(5))
    play(me, opponent, games=LOST, on=day(2))
    play(me, opponent, games=WON, partner=PlayerFactory.create(), on=day(3))
    play(
        me,
        opponent,
        games=LOST,
        partner=PlayerFactory.create(),
        team=Team.B,
        on=day(4),
    )
    play(me, opponent, games=LOST, partner=PlayerFactory.create(), on=day(4))
    # Played, but neither won nor lost.
    play(me, opponent, games=EVEN, on=day(1))
    play(me, opponent, games=(), on=day(1))

    assert ask(client) == {
        "state": "ready",
        "minimum": 3,
        "needed": 0,
        "opponents": [
            {
                "opponent": {
                    "code": opponent.public_code,
                    "display_name": opponent.display_name,
                },
                "last_met_on": day(5).isoformat(),
                "overall": record(8, 3, 3),
                "singles": record(5, 2, 1),
                "doubles": record(3, 1, 2),
            }
        ],
    }


def test_every_opponent_has_the_numbers_of_the_head_to_head(
    client: Client, me: Player
) -> None:
    first, second, third = (PlayerFactory.create() for _ in range(3))
    for number, rating_format in enumerate(
        (RatingFormat.DOUBLES, *DOUBLES_CATEGORIES), start=1
    ):
        play(
            me,
            first,
            second,
            games=WON if number % 2 else LOST,
            team=Team.A if number < 3 else Team.B,
            on=day(number),
            rating_format=rating_format,
        )
    play(me, first, games=LOST, team=Team.B)
    play(me, first, games=())
    play(me, second, games=EVEN)
    # Each is also a partner once, which is no meeting.
    play(me, third, partner=first, games=LOST)
    play(me, third, partner=second, games=WON)
    play(me, third, games=LOST)

    body = ask(client)

    assert set(codes(body)) == {player.public_code for player in (first, second, third)}
    assert_same_as_head_to_head(client, me, body)


@pytest.mark.parametrize("change", ["private stats", "aged 13 to 17"])
def test_an_opponents_settings_and_age_are_not_read(
    client: Client, me: Player, change: str
) -> None:
    opponent = PlayerFactory.create(minor=change == "aged 13 to 17")
    if change == "private stats":
        update_privacy(
            player=opponent,
            actor=opponent.account,
            changes={"stats_visibility": Visibility.PRIVATE},
        )
    play_times(me, opponent, 3)

    body = ask(client)

    assert body["opponents"][0]["opponent"] == {
        "code": opponent.public_code,
        "display_name": opponent.display_name,
    }
    assert_same_as_head_to_head(client, me, body)


def test_a_match_as_partners_is_not_a_meeting(client: Client, me: Player) -> None:
    other = PlayerFactory.create()
    for _ in range(4):
        play(me, PlayerFactory.create(), partner=other)
    play_times(me, other, 2)

    # The two singles matches alone: one more to go.
    assert ask(client) == EMPTY | {"state": "sparse", "needed": 1}


@pytest.mark.parametrize(
    "status", [MatchStatus.PENDING, MatchStatus.DISPUTED, MatchStatus.VOIDED]
)
def test_a_match_that_is_not_confirmed_is_left_out(
    client: Client, me: Player, status: MatchStatus
) -> None:
    opponent = PlayerFactory.create()
    play_times(me, opponent, 2)
    play(me, opponent, status=status)

    assert ask(client) == EMPTY | {"state": "sparse", "needed": 1}


def test_a_held_match_is_left_out(client: Client, me: Player) -> None:
    opponent = PlayerFactory.create()
    play_times(me, opponent, 2)
    held = play(me, opponent)
    other, _ = saved_match(status=MatchStatus.PENDING)
    MatchFlag.objects.create(
        match=other, reason=FlagReason.POSSIBLE_DUPLICATE, duplicate_of=held
    )

    assert ask(client) == EMPTY | {"state": "sparse", "needed": 1}


def test_only_the_accounts_own_matches_count(client: Client, me: Player) -> None:
    opponent = PlayerFactory.create()
    play_times(PlayerFactory.create(), opponent, 5)
    play_times(me, opponent, 1)

    assert ask(client) == EMPTY | {"state": "sparse", "needed": 2}


# Who is listed, and in what order


def test_an_account_with_no_match_gets_the_empty_answer(client: Client) -> None:
    assert ask(client) == EMPTY


def test_an_account_with_no_player_gets_the_empty_answer() -> None:
    assert ask(signed_in(UserFactory.create())) == EMPTY


def test_an_opponent_is_listed_from_three_matches(client: Client, me: Player) -> None:
    opponent = PlayerFactory.create()
    for played, needed in ((1, 2), (2, 1)):
        play(me, opponent)
        assert ask(client) == EMPTY | {"state": "sparse", "needed": needed}, played

    # Singles and doubles count together.
    play(me, opponent, partner=PlayerFactory.create())

    body = ask(client)
    assert (body["state"], body["needed"]) == ("ready", 0)
    assert codes(body) == [opponent.public_code]


def test_an_opponent_under_the_minimum_is_left_out(client: Client, me: Player) -> None:
    often, seldom = PlayerFactory.create(), PlayerFactory.create()
    play_times(me, often, 3)
    play_times(me, seldom, 2)

    response = client.get(PATH)

    assert codes(response.json()) == [often.public_code]
    assert seldom.public_code not in response.content.decode()


def test_opponents_are_ordered_by_matches_then_last_met_then_code(
    client: Client, me: Player
) -> None:
    most, recent = PlayerFactory.create(), PlayerFactory.create()
    low, high = sorted(
        (PlayerFactory.create(), PlayerFactory.create()),
        key=lambda player: player.public_code,
    )
    play_times(me, most, 4, on=day(1), games=LOST)
    # More wins do not go first: this is no ranking by result.
    play_times(me, high, 3, on=day(2), games=WON)
    play_times(me, low, 3, on=day(2), games=LOST)
    play_times(me, recent, 2, on=day(1), games=LOST)
    play(me, recent, on=day(3), games=LOST)

    assert codes(ask(client)) == [
        player.public_code for player in (most, recent, low, high)
    ]


def test_at_most_ten_opponents_are_listed(client: Client, me: Player) -> None:
    opponents = [PlayerFactory.create() for _ in range(FREQUENT_OPPONENTS_LIMIT + 1)]
    for number, opponent in enumerate(opponents, start=1):
        play_times(me, opponent, 3, on=day(number))

    # The one met longest ago is left out.
    assert codes(ask(client)) == [
        opponent.public_code for opponent in reversed(opponents[1:])
    ]


# Hidden opponents


def merged(name: str, overall: dict[str, int], **by_format: Any) -> dict[str, Any]:
    return {
        "opponent": {"code": None, "display_name": name},
        "last_met_on": None,
        "overall": overall,
        "singles": by_format.get("singles", overall),
        "doubles": by_format.get("doubles", record(0, 0, 0)),
    }


@pytest.mark.parametrize(
    ("hide", "name"),
    [
        ((deactivate, deactivate, deactivate), "Inactive player"),
        ((delete, delete, delete), "Deleted player"),
        ((delete, deactivate, delete), "Inactive player"),
    ],
)
def test_hidden_opponents_are_merged_whatever_each_ones_matches(
    client: Client, me: Player, hide: Any, name: str
) -> None:
    opponents = [PlayerFactory.create() for _ in range(3)]
    before = [
        value
        for opponent in opponents
        for value in (
            opponent.public_code,
            opponent.display_name,
            opponent.account.email,
        )
    ]
    for opponent, games in zip(opponents, (WON, LOST, WON), strict=True):
        play(me, opponent, games=games)
    # One match each: none of them would be listed.
    assert ask(client)["opponents"] == []
    for opponent, hidden in zip(opponents, hide, strict=True):
        hidden(opponent)

    response = client.get(PATH)

    assert response.json() == {
        "state": "ready",
        "minimum": 3,
        "needed": 0,
        "opponents": [merged(name, record(3, 2, 1))],
    }
    text = response.content.decode()
    for value in (*before, DELETED_EMAIL_DOMAIN):
        assert value not in text


def test_hidden_opponents_under_the_minimum_show_nothing(
    client: Client, me: Player
) -> None:
    hidden = PlayerFactory.create()
    play_times(me, hidden, 2)
    deactivate(hidden)
    assert ask(client) == EMPTY

    # needed goes by the opponent the player can still meet.
    play(me, PlayerFactory.create())
    assert ask(client) == EMPTY | {"state": "sparse", "needed": 2}


def test_a_match_with_two_hidden_opponents_counts_once(
    client: Client, me: Player
) -> None:
    first, second = PlayerFactory.create(), PlayerFactory.create()
    play(me, first, second, games=WON)
    play(me, first, second, games=LOST, team=Team.B)
    deactivate(first)
    deactivate(second)
    assert ask(client) == EMPTY

    play(me, first, games=WON)

    assert ask(client)["opponents"] == [
        merged(
            "Inactive player",
            record(3, 2, 1),
            singles=record(1, 1, 0),
            doubles=record(2, 1, 1),
        )
    ]


def test_a_match_with_one_hidden_opponent_counts_for_both(
    client: Client, me: Player
) -> None:
    hidden, shown = PlayerFactory.create(), PlayerFactory.create()
    for _ in range(3):
        play(me, hidden, shown)
    deactivate(hidden)

    body = ask(client)

    assert codes(body) == [shown.public_code, None]
    assert [item["doubles"] for item in body["opponents"]] == [record(3, 3, 0)] * 2


def test_the_merged_item_is_last_and_outside_the_limit(
    client: Client, me: Player
) -> None:
    hidden = PlayerFactory.create()
    play_times(me, hidden, 5, on=day(30))
    deactivate(hidden)
    for _ in range(FREQUENT_OPPONENTS_LIMIT + 1):
        play_times(me, PlayerFactory.create(), 3)

    listed = codes(ask(client))

    assert len(listed) == FREQUENT_OPPONENTS_LIMIT + 1
    assert listed.index(None) == FREQUENT_OPPONENTS_LIMIT


# What the answer holds


def test_the_answer_holds_these_keys_and_no_doubles_category(
    client: Client, me: Player
) -> None:
    opponent = PlayerFactory.create()
    matches = [
        play(me, opponent, partner=PlayerFactory.create(), rating_format=category)
        for category in DOUBLES_CATEGORIES
    ]

    response = client.get(PATH)

    body = response.json()
    assert set(body) == {"state", "minimum", "needed", "opponents"}
    (item,) = body["opponents"]
    assert set(item) == {"opponent", "last_met_on", "overall", "singles", "doubles"}
    assert set(item["opponent"]) == {"code", "display_name"}
    for part in ("overall", "singles", "doubles"):
        assert set(item[part]) == {"matches_played", "wins", "losses"}
    text = response.content.decode()
    for value in (*DOUBLES_CATEGORIES, *(match.public_code for match in matches)):
        assert value not in text


def test_the_schemas_have_no_doubles_category() -> None:
    schemas = api.get_openapi_schema()["components"]["schemas"]
    text = json.dumps([schemas["FrequentOpponentsOut"], schemas["FrequentOpponentOut"]])

    for value in (*DOUBLES_CATEGORIES, "rating_format", "gender_division"):
        assert value not in text


# The service and its queries


def test_the_records_service_applies_no_minimum_and_no_limit(me: Player) -> None:
    opponents = [PlayerFactory.create() for _ in range(FREQUENT_OPPONENTS_LIMIT + 1)]
    for opponent in opponents:
        play(me, opponent)
    deactivate(opponents[0])

    found = opponent_records(me, me.account)

    one = Counts(matches_played=1, wins=1, losses=0)
    against = HeadToHead(overall=one, singles=one, doubles=Counts())
    assert found == [
        *(
            OpponentRecord(player.public_code, player.display_name, against, DAY)
            for player in sorted(opponents[1:], key=lambda one: one.public_code)
        ),
        OpponentRecord(None, "Inactive player", against, None),
    ]


def test_the_services_take_a_fixed_number_of_queries(
    me: Player, django_assert_num_queries: "DjangoAssertNumQueries"
) -> None:
    for expected in (2, 4):
        for _ in range(2):
            play_times(me, PlayerFactory.create(), 3)
        with django_assert_num_queries(1):
            assert len(opponent_records(me, me.account)) == expected
        with django_assert_num_queries(2):
            assert len(frequent_opponents(me.account).opponents) == expected


def test_the_request_queries_do_not_grow_and_read_no_rating(
    client: Client, me: Player
) -> None:
    play(me, PlayerFactory.create())
    ask(client)
    with CaptureQueriesContext(connection) as few:
        ask(client)
    hidden = PlayerFactory.create()
    play_times(me, hidden, 3)
    deactivate(hidden)
    for _ in range(4):
        play_times(me, PlayerFactory.create(), 3)
    with CaptureQueriesContext(connection) as many:
        assert len(ask(client)["opponents"]) == 5

    assert len(many) == len(few)
    assert not any("ratings_" in query["sql"] for query in many.captured_queries)


# Who may ask


def test_an_answer_is_not_stored(client: Client) -> None:
    response = client.get(PATH)

    assert response.status_code == 200
    assert "no-store" in response["Cache-Control"]


def test_a_signed_out_request_gets_401() -> None:
    assert Client().get(PATH).status_code == 401


def test_an_inactive_account_gets_401(client: Client, me: Player) -> None:
    assert client.get(PATH).status_code == 200
    deactivate(me)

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
