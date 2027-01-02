"""Upsets, best wins, and results by rating gap at
/api/v1/me/insights/highlights (#731).

A signed-in Account's own Player only, from the values the engine stored
for each match (``ratings.MatchUpdate``, ADR 0162). A match with a player
whose rating is hidden shows nowhere and is only counted as left out.
Made-up data only.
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
from apps.insights.highlights import (
    BEST_WINS_LIMIT,
    BEST_WINS_MINIMUM,
    RATING_GAP_MINIMUM,
    UPSET_CHANCE,
    UPSETS_LIMIT,
    UPSETS_MINIMUM,
    highlights,
    rating_gap,
)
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
from apps.ratings.tests.factories import make_replay
from config.api import api

if TYPE_CHECKING:
    from pytest_django import DjangoAssertNumQueries

pytestmark = pytest.mark.django_db

PATH = "/api/v1/me/insights/highlights"
NOW = datetime(2026, 6, 15, 12, 0, tzinfo=UTC)
DAY = date(2026, 6, 1)
# As (the player's team, the other team).
WON = ((11, 5), (11, 7))
LOST = ((5, 11), (7, 11))
EVEN = ((11, 5), (5, 11))
GAPS: list[tuple[str, float | None, float | None]] = [
    ("much_lower", None, -0.7),
    ("lower", -0.7, -0.25),
    ("even", -0.25, 0.25),
    ("higher", 0.25, 0.7),
    ("much_higher", 0.7, None),
]


def gap_group(name: str, **values: Any) -> dict[str, Any]:
    """A rating gap group, empty unless ``values`` say otherwise."""
    [(gap_from, gap_to)] = [(low, high) for found, low, high in GAPS if found == name]
    return {
        "name": name,
        "gap_from": gap_from,
        "gap_to": gap_to,
        "state": "empty",
        "minimum": 5,
        "needed": 5,
        "matches_count": 0,
        "won": 0,
        "lost": 0,
        "share": None,
        "provisional": False,
        **values,
    }


def empty(match_format: str = "singles", left_out: int = 0) -> dict[str, Any]:
    return {
        "format": match_format,
        "matches_compared": 0,
        "matches_left_out": left_out,
        "upsets": {
            "state": "empty",
            "minimum": 1,
            "needed": 1,
            "won_count": 0,
            "lost_count": 0,
            "matches_left_out": left_out,
            "won": [],
            "lost": [],
        },
        "best_wins": {
            "state": "empty",
            "minimum": 3,
            "needed": 3,
            "wins_count": 0,
            "matches": [],
        },
        "rating_gaps": [gap_group(name) for name, _, _ in GAPS],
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
    chance: float | None = 0.5,
    ratings: tuple[float, float] = (3.5, 3.5),
    games: Sequence[tuple[int, int]] = WON,
    team: Team = Team.A,
    on: date = DAY,
    replay: RatingReplay | None = None,
    others: Sequence[Player] | None = None,
    store: bool = True,
    **values: Any,
) -> Match:
    """A match of ``me`` on ``team``, with what the engine stored for it.

    ``chance``, ``ratings`` (own team, other team) and ``games`` are from
    their side. Singles, or doubles with three ``others`` (partner first).
    """
    people = list(others) if others is not None else [PlayerFactory.create()]
    doubles = len(people) == 3
    mine = [me, people.pop(0)] if doubles else [me]
    other = Team.B if team == Team.A else Team.A
    on_a = team == Team.A
    match, _ = saved_match(
        match_format=MatchFormat.DOUBLES if doubles else MatchFormat.SINGLES,
        players={team: mine, other: people},
        games=games if on_a else [(b, a) for a, b in games],
        played_on=on,
        **values,
    )
    if store:
        stored = {
            player.public_code: {
                "rating_before": rating,
                "rating_after": rating,
                "delta": 0.0,
                "reliability_after": reliability,
            }
            for players, rating, reliability in (
                (mine, ratings[0], 70.0),
                (people, ratings[1], 60.0),
            )
            for player in players
        }
        MatchUpdate(
            match=match,
            replay=replay,
            rating_format=RatingFormat.DOUBLES if doubles else RatingFormat.SINGLES,
            expected_a=0.5,
            actual_a=0.5,
            win_probability_a=chance if on_a or chance is None else 1 - chance,
            players=stored,
        ).save()
    return match


def codes(matches: list[dict[str, Any]]) -> list[str]:
    return [match["code"] for match in matches]


def gap(body: dict[str, Any], name: str) -> dict[str, Any]:
    [found] = [group for group in body["rating_gaps"] if group["name"] == name]
    return found  # type: ignore[no-any-return]


def deactivate(player: Player) -> None:
    player.account.is_active = False
    player.account.save(update_fields=["is_active"])


# The operation


def test_the_operation_is_get_my_highlights() -> None:
    operation = api.get_openapi_schema()["paths"][PATH]["get"]

    assert operation["operationId"] == "get_my_highlights"
    assert [
        (parameter["name"], parameter["required"])
        for parameter in operation["parameters"]
    ] == [("format", True)]


def test_the_minimums_and_the_limits_are_these() -> None:
    assert (UPSETS_MINIMUM, BEST_WINS_MINIMUM, RATING_GAP_MINIMUM) == (1, 3, 5)
    assert (UPSET_CHANCE, UPSETS_LIMIT, BEST_WINS_LIMIT) == (0.4, 10, 5)


def test_the_whole_answer(client: Client, me: Player, replay: RatingReplay) -> None:
    rival: Player = PlayerFactory.create()
    named = {"code": rival.public_code, "display_name": rival.display_name}
    upset = play(
        me, others=[rival], chance=0.25, ratings=(3.5, 4.0), on=day(1), replay=replay
    )
    lost = play(
        me,
        others=[rival],
        chance=0.75,
        ratings=(3.5, 3.25),
        games=LOST,
        on=day(2),
        replay=replay,
    )
    for number in (3, 4):
        play(me, others=[rival], on=day(number), replay=replay)
    play(me, others=[rival], on=day(5), store=False)

    response = client.get(PATH, {"format": "singles"})

    assert response.status_code == 200
    assert "no-store" in response["Cache-Control"]
    body = response.json()
    shown_upset = {
        "code": upset.public_code,
        "played_on": "2026-06-01",
        "result": "win",
        "win_chance": 0.25,
        "opponents": [named],
        "opponent_rating": 4.0,
        "opponent_reliability": 60.0,
        "provisional": False,
    }
    best_wins = body["best_wins"].pop("matches")
    assert best_wins[0] == shown_upset
    assert [win["opponent_rating"] for win in best_wins] == [4.0, 3.5, 3.5]
    assert body == {
        "format": "singles",
        "matches_compared": 4,
        "matches_left_out": 1,
        "upsets": {
            "state": "ready",
            "minimum": 1,
            "needed": 0,
            "won_count": 1,
            "lost_count": 1,
            "matches_left_out": 1,
            "won": [shown_upset],
            "lost": [
                {
                    "code": lost.public_code,
                    "played_on": "2026-06-02",
                    "result": "loss",
                    "win_chance": 0.75,
                    "opponents": [named],
                    "opponent_rating": 3.25,
                    "opponent_reliability": 60.0,
                    "provisional": False,
                }
            ],
        },
        "best_wins": {"state": "ready", "minimum": 3, "needed": 0, "wins_count": 3},
        "rating_gaps": [
            gap_group("much_lower"),
            gap_group("lower", state="sparse", needed=4, matches_count=1, lost=1),
            gap_group("even", state="sparse", needed=3, matches_count=2, won=2),
            gap_group("higher", state="sparse", needed=4, matches_count=1, won=1),
            gap_group("much_higher"),
        ],
        "demonstration": True,
    }


# Upsets


@pytest.mark.parametrize("team", list(Team))
@pytest.mark.parametrize(
    ("chance", "games", "won", "lost"),
    [
        (0.39, WON, 1, 0),
        (0.61, LOST, 0, 1),
        # The favorite won.
        (0.39, LOST, 0, 0),
        (0.61, WON, 0, 0),
        # The winner's chance is exactly 40 percent: no upset.
        (0.4, WON, 0, 0),
        (0.6, LOST, 0, 0),
        # A chance of 0 is a chance, not a missing one.
        (0.0, WON, 1, 0),
        (1.0, LOST, 0, 1),
        # Nobody won.
        (0.1, EVEN, 0, 0),
        (0.9, EVEN, 0, 0),
    ],
)
def test_an_upset_is_a_win_with_under_a_40_percent_chance(
    client: Client,
    me: Player,
    team: Team,
    chance: float,
    games: tuple[tuple[int, int], ...],
    won: int,
    lost: int,
) -> None:
    play(me, team=team, chance=chance, games=games)

    upsets = ask(client)["upsets"]

    assert (upsets["won_count"], upsets["lost_count"]) == (won, lost)
    assert (len(upsets["won"]), len(upsets["lost"])) == (won, lost)
    assert upsets["matches_left_out"] == 0
    for match in upsets["won"] + upsets["lost"]:
        assert match["win_chance"] == pytest.approx(chance)


def test_a_match_with_no_stored_chance_is_left_out_of_upsets_only(
    client: Client, me: Player
) -> None:
    for number in range(1, 4):
        play(me, chance=None, on=day(number))
    play(me, store=False, on=day(4))

    body = ask(client)

    assert (body["matches_compared"], body["matches_left_out"]) == (3, 1)
    assert body["upsets"] == {**empty(left_out=4)["upsets"]}
    assert [win["win_chance"] for win in body["best_wins"]["matches"]] == [None] * 3
    assert gap(body, "even")["matches_count"] == 3


def test_upsets_are_newest_first_and_at_most_ten_each_way(
    client: Client, me: Player
) -> None:
    others = [PlayerFactory.create()]
    won = [
        play(me, others=others, chance=0.2, on=day(number)).public_code
        for number in range(1, 13)
    ]
    lost = [
        play(me, others=others, chance=0.8, games=LOST, on=day(number)).public_code
        for number in range(1, 12)
    ]

    upsets = ask(client)["upsets"]

    assert (upsets["won_count"], upsets["lost_count"]) == (12, 11)
    assert codes(upsets["won"]) == won[::-1][:10]
    assert codes(upsets["lost"]) == lost[::-1][:10]


# Best wins


def test_best_wins_go_by_the_opposing_rating_then_newest(
    client: Client, me: Player
) -> None:
    found = {
        number: play(me, ratings=(3.0, rating), on=day(number)).public_code
        for number, rating in enumerate((3.5, 4.5, 3.0, 4.5, 4.0, 2.5, 3.25), start=1)
    }
    play(me, ratings=(3.0, 6.0), games=LOST, on=day(8))
    play(me, ratings=(3.0, 6.0), games=EVEN, on=day(9))

    best = ask(client)["best_wins"]

    assert best["wins_count"] == 7
    assert codes(best["matches"]) == [found[number] for number in (4, 2, 5, 1, 7)]


def test_best_wins_list_nothing_under_three_wins(client: Client, me: Player) -> None:
    for number in (1, 2):
        play(me, on=day(number))
    play(me, games=LOST, on=day(3))

    assert ask(client)["best_wins"] == {
        "state": "sparse",
        "minimum": 3,
        "needed": 1,
        "wins_count": 2,
        "matches": [],
    }

    play(me, on=day(4))

    best = ask(client)["best_wins"]
    assert (best["state"], best["needed"], len(best["matches"])) == ("ready", 0, 3)


# Rating gaps


@pytest.mark.parametrize(
    ("difference", "name"),
    [
        (-2.0, "much_lower"),
        (-0.7, "much_lower"),
        (-0.69, "lower"),
        (-0.25, "lower"),
        (-0.24, "even"),
        (0.0, "even"),
        (0.24, "even"),
        (0.25, "higher"),
        (0.69, "higher"),
        (0.7, "much_higher"),
        (2.0, "much_higher"),
    ],
)
def test_each_gap_has_one_group(difference: float, name: str) -> None:
    assert rating_gap(difference).name == name


@pytest.mark.parametrize("team", list(Team))
@pytest.mark.parametrize(
    ("other", "name"),
    [
        (2.7, "much_lower"),
        (3.0, "lower"),
        (3.5, "even"),
        (4.0, "higher"),
        (4.3, "much_higher"),
    ],
)
def test_the_gap_is_the_other_teams_rating_minus_the_players(
    client: Client, me: Player, team: Team, other: float, name: str
) -> None:
    play(me, team=team, ratings=(3.5, other))

    body = ask(client)

    assert body["rating_gaps"] == [
        gap_group(name, state="sparse", needed=4, matches_count=1, won=1)
        | ({"provisional": True})
        if group == name
        else gap_group(group)
        for group, _, _ in GAPS
    ]


def test_a_group_has_a_share_from_five_matches(
    client: Client, me: Player, replay: RatingReplay
) -> None:
    for number, games in enumerate((WON, WON, WON, LOST), start=1):
        play(me, games=games, on=day(number), replay=replay)
    assert gap(ask(client), "even") == gap_group(
        "even", state="sparse", needed=1, matches_count=4, won=3, lost=1
    )

    play(me, games=EVEN, on=day(5), replay=replay)

    assert gap(ask(client), "even") == gap_group(
        "even",
        state="ready",
        needed=0,
        matches_count=5,
        won=3,
        lost=1,
        share=0.75,
    )


def test_a_group_with_no_win_or_loss_has_no_share(client: Client, me: Player) -> None:
    for number in range(1, 6):
        play(me, games=EVEN, on=day(number))

    even = gap(ask(client), "even")

    assert (even["state"], even["matches_count"]) == ("ready", 5)
    assert (even["won"], even["lost"], even["share"]) == (0, 0, None)


# Doubles


def test_doubles_names_both_opponents_and_no_partner_or_category(
    client: Client, me: Player
) -> None:
    Player.objects.filter(pk=me.pk).update(gender_division=GenderDivision.MENS)
    partner, first, second = (
        PlayerFactory.create(gender_division=division)
        for division in (
            GenderDivision.WOMENS,
            GenderDivision.MENS,
            GenderDivision.WOMENS,
        )
    )
    match = play(
        me,
        others=[partner, first, second],
        chance=0.2,
        ratings=(3.0, 4.0),
        rating_format=RatingFormat.MIXED_DOUBLES,
    )
    # The category's own row, which would be an upset the other way.
    MatchUpdate(
        match=match,
        replay=None,
        rating_format=RatingFormat.MIXED_DOUBLES,
        expected_a=0.5,
        actual_a=0.5,
        win_probability_a=0.9,
        players={},
    ).save()

    response = client.get(PATH, {"format": "doubles"})

    body = response.json()
    assert (body["matches_compared"], body["matches_left_out"]) == (1, 0)
    [upset] = body["upsets"]["won"]
    assert (upset["win_chance"], upset["opponent_rating"]) == (0.2, 4.0)
    assert [opponent["code"] for opponent in upset["opponents"]] == [
        first.public_code,
        second.public_code,
    ]
    text = response.content.decode().lower()
    assert partner.public_code.lower() not in text
    for word in ("mixed", "doubles_men", "doubles_women", "gender"):
        assert word not in text


def test_a_match_with_only_its_category_row_is_left_out(
    client: Client, me: Player
) -> None:
    others = [PlayerFactory.create() for _ in range(3)]
    match = play(
        me, others=others, store=False, rating_format=RatingFormat.MIXED_DOUBLES
    )
    MatchUpdate(
        match=match,
        replay=None,
        rating_format=RatingFormat.MIXED_DOUBLES,
        expected_a=0.5,
        actual_a=0.5,
        win_probability_a=0.1,
        players={},
    ).save()

    assert ask(client, "doubles") == empty("doubles", left_out=1)


def test_singles_and_doubles_are_apart(client: Client, me: Player) -> None:
    play(me, chance=0.2)

    assert ask(client, "singles")["matches_compared"] == 1
    assert ask(client, "doubles") == empty("doubles")


# Live rows, voids, and the time before a replay


def test_a_live_updates_values_are_provisional_until_a_replay(
    client: Client, me: Player
) -> None:
    matches = [
        play(me, store=False, on=day(number), confirm=[(Team.A, 0), (Team.B, 0)])
        for number in (1, 2, 3)
    ]
    assert ask(client) == empty(left_out=3)

    for match in matches:
        update_ratings_for_match(match.pk)
    body = ask(client)
    assert body["matches_compared"] == 3
    assert [win["provisional"] for win in body["best_wins"]["matches"]] == [True] * 3
    marked = {
        group["name"]: group["provisional"]
        for group in body["rating_gaps"]
        if group["matches_count"]
    }
    assert set(marked.values()) == {True}

    recompute_ratings()
    body = ask(client)
    assert [win["provisional"] for win in body["best_wins"]["matches"]] == [False] * 3
    assert not any(group["provisional"] for group in body["rating_gaps"])


def test_one_provisional_match_marks_its_group_only(
    client: Client, me: Player, replay: RatingReplay
) -> None:
    play(me, on=day(1), replay=replay)
    play(me, on=day(2))
    play(me, on=day(3), ratings=(3.5, 4.5), replay=replay)

    body = ask(client)

    assert gap(body, "even")["provisional"] is True
    assert gap(body, "much_higher")["provisional"] is False


def test_before_the_first_replay_everything_is_empty(
    client: Client, me: Player
) -> None:
    for number in range(1, 7):
        play(me, store=False, on=day(number))

    assert ask(client) == empty(left_out=6)


@pytest.mark.parametrize(
    "status", [MatchStatus.PENDING, MatchStatus.DISPUTED, MatchStatus.VOIDED]
)
def test_a_match_that_does_not_count_is_nowhere(
    client: Client, me: Player, status: MatchStatus
) -> None:
    raw_update(play(me, chance=0.2), status=status)

    assert ask(client) == empty()


def test_a_held_match_is_nowhere(client: Client, me: Player) -> None:
    held = play(me, chance=0.2)
    MatchFlag.objects.create(
        match=held,
        reason=FlagReason.POSSIBLE_DUPLICATE,
        duplicate_of=play(PlayerFactory.create()),
    )

    assert ask(client) == empty()


def test_a_voided_match_is_gone_before_and_after_the_replay(
    client: Client, me: Player
) -> None:
    kept, voided = (
        play(me, store=False, on=day(number), confirm=[(Team.A, 0), (Team.B, 0)])
        for number in (1, 2)
    )
    recompute_ratings()
    assert ask(client)["matches_compared"] == 2

    void_for_test(voided)
    assert (ask(client)["matches_compared"], ask(client)["matches_left_out"]) == (1, 0)
    recompute_ratings()

    body = ask(client)
    assert (body["matches_compared"], body["matches_left_out"]) == (1, 0)
    assert voided.public_code not in json.dumps(body)
    assert kept.status == MatchStatus.CONFIRMED


def test_only_the_accounts_own_matches_count(client: Client) -> None:
    play(PlayerFactory.create(), chance=0.2)

    assert ask(client) == empty()


# Players whose rating is hidden


@pytest.mark.parametrize("how", ["inactive", "deleted"])
@pytest.mark.parametrize("who", [0, 1, 2])
def test_a_match_with_a_hidden_player_is_in_no_part(
    client: Client, me: Player, who: int, how: str
) -> None:
    """The partner, or either opponent, in wins and losses that would show."""
    others = [PlayerFactory.create() for _ in range(3)]
    for number in range(1, 4):
        play(me, others=others, chance=0.2, ratings=(3.0, 4.0), on=day(number))
        play(me, others=others, chance=0.8, games=LOST, on=day(number + 3))
    before = ask(client, "doubles")
    assert (before["upsets"]["won_count"], before["upsets"]["lost_count"]) == (3, 3)
    assert before["best_wins"]["state"] == "ready"

    hidden = others[who]
    if how == "deleted":
        delete_account(hidden.account, actor=hidden.account)
    else:
        deactivate(hidden)

    assert ask(client, "doubles") == empty("doubles", left_out=6)


def test_a_hidden_player_changes_nothing_about_the_other_matches(
    client: Client, me: Player
) -> None:
    rival: Player = PlayerFactory.create()
    for number in range(1, 6):
        play(me, chance=0.2, ratings=(3.0, 4.0), on=day(number))
    without = ask(client)
    play(me, others=[rival], chance=0.1, ratings=(3.0, 7.0), on=day(6))
    assert ask(client) != without

    deactivate(rival)

    left_out = {"matches_left_out": 1}
    assert ask(client) == {
        **without,
        **left_out,
        "upsets": {**without["upsets"], **left_out},
    }


# The engine's values


def test_the_values_are_the_engines() -> None:
    varied_ledger()
    recompute_ratings()
    updates = {
        (update.match_code, update.rating_format): update
        for update in run_replay(counted_engine_matches(), NOW.date()).updates
    }
    checked = 0
    for player in Player.objects.select_related("account"):
        rows = {
            (row.match.public_code): row.team
            for row in MatchParticipant.objects.filter(player=player).select_related(
                "match"
            )
        }
        for match_format in ("singles", "doubles"):
            body = ask(signed_in(player.account), match_format)
            shown = {
                match["code"]: match
                for match in (
                    *body["upsets"]["won"],
                    *body["upsets"]["lost"],
                    *body["best_wins"]["matches"],
                )
            }
            for code, match in shown.items():
                update = updates[code, match_format]
                chance_a = update.win_probability_a
                assert chance_a is not None
                on_a = rows[code] == Team.A
                assert match["win_chance"] == (chance_a if on_a else 1 - chance_a)
                theirs = [
                    update.players[opponent["code"]] for opponent in match["opponents"]
                ]
                assert match["opponent_rating"] == pytest.approx(
                    sum(value.rating_before for value in theirs) / len(theirs)
                )
                assert match["opponent_reliability"] == pytest.approx(
                    sum(value.reliability_after for value in theirs) / len(theirs)
                )
                checked += 1
    assert checked


# Who may ask, and for what


def test_an_account_with_no_player_gets_the_empty_answer(
    django_assert_num_queries: "DjangoAssertNumQueries",
) -> None:
    account = UserFactory.create()

    assert ask(signed_in(account)) == empty()
    with django_assert_num_queries(1):
        highlights(account, MatchFormat.SINGLES)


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


def test_it_takes_three_queries_and_two_with_nothing_to_compare(
    me: Player, django_assert_num_queries: "DjangoAssertNumQueries"
) -> None:
    play(me, store=False)
    with django_assert_num_queries(2):
        highlights(me.account, MatchFormat.SINGLES)

    for number in range(2, 5):
        play(me, on=day(number))
    with django_assert_num_queries(3):
        found = highlights(me.account, MatchFormat.SINGLES)

    assert found.matches_compared == 3


def test_the_requests_queries_do_not_grow_with_matches(
    client: Client, me: Player
) -> None:
    play(me)
    ask(client)
    with CaptureQueriesContext(connection) as one:
        assert ask(client)["matches_compared"] == 1

    for number in range(2, 8):
        play(me, chance=0.2, on=day(number))
    with CaptureQueriesContext(connection) as many:
        assert ask(client)["matches_compared"] == 7

    assert len(many) == len(one)
