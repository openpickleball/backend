"""A head-to-head record at
/api/v1/players/{code}/stats/head-to-head/{opponent_code} (issue #56).

Sign-in is required. When the viewer is one of the two players, they see
the record whatever either player's settings, as long as the other
player's Account is active. Anyone else sees it only while both players'
``stats_visibility`` shows them both players (ADR 0097: the match
history has no setting). Every refusal gets the same 404 as an unknown or malformed code.

The record counts counted matches where the two played on opposite
teams, from ``{code}``'s side, overall and in singles and doubles, never
by doubles category. Made-up data only.
"""

from collections.abc import Iterator
from typing import Any

import pytest
from django.core.cache import cache
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from pytest_django import DjangoAssertNumQueries

from apps.accounts.tests.factories import UserFactory
from apps.matches.models import (
    FlagReason,
    MatchFlag,
    MatchFormat,
    MatchStatus,
    RatingFormat,
    Team,
)
from apps.players.models import Player, PlayerPrivacy, Visibility
from apps.players.services import update_privacy
from apps.players.tests.factories import PlayerFactory
from apps.public_ids.codes import CodeType, generate
from apps.ratings.records import HeadToHead, RecordCounts, head_to_head
from apps.ratings.tests.builders import saved_match

pytestmark = pytest.mark.django_db

NOT_FOUND = {"code": "not_found", "message": "Not found.", "errors": []}
WON = ((11, 5), (11, 7))
LOST = ((5, 11), (7, 11))
TIED = ((11, 5), (5, 11))
SETTINGS = ("stats_visibility",)
ZERO = {"matches_played": 0, "wins": 0, "losses": 0}


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    # The per-Account throttle's counters live in the cache.
    cache.clear()
    yield
    cache.clear()


def h2h(client: Client, code: str, opponent_code: str) -> Any:
    return client.get(f"/api/v1/players/{code}/stats/head-to-head/{opponent_code}")


def signed_in(account: Any) -> Client:
    client = Client()
    client.force_login(account)
    return client


def make_private(player: Player, *settings: str) -> None:
    update_privacy(
        player=player,
        actor=player.account,
        changes=dict.fromkeys(settings or SETTINGS, Visibility.PRIVATE),
    )
    # The deprecated column too (ADR 0097), which nothing here reads.
    PlayerPrivacy.objects.filter(player=player).update(
        match_history_visibility=Visibility.PRIVATE
    )


def deactivate(player: Player) -> None:
    account = player.account
    account.is_active = False
    account.save(update_fields=["is_active"])


def singles(player: Player, opponent: Player, games: Any = WON, **extra: Any) -> None:
    """A singles match with ``player`` on team A."""
    saved_match(
        match_format=MatchFormat.SINGLES,
        players={Team.A: [player], Team.B: [opponent]},
        games=games,
        **extra,
    )


def doubles(player: Player, opponent: Player, games: Any = WON, **extra: Any) -> None:
    """A doubles match with ``player`` on team A and ``opponent`` on team B."""
    saved_match(
        players={
            Team.A: [player, PlayerFactory.create()],
            Team.B: [opponent, PlayerFactory.create()],
        },
        games=games,
        **extra,
    )


def record(played: int, wins: int, losses: int) -> dict[str, int]:
    return {"matches_played": played, "wins": wins, "losses": losses}


@pytest.fixture
def player() -> Player:
    return PlayerFactory.create()


@pytest.fixture
def opponent() -> Player:
    return PlayerFactory.create()


# Who may see it


def test_a_signed_out_request_gets_401(player: Player, opponent: Player) -> None:
    response = h2h(Client(), player.public_code, opponent.public_code)

    assert response.status_code == 401
    assert response.json()["code"] == "unauthorized"


def test_the_player_sees_it_whatever_both_settings(
    player: Player, opponent: Player
) -> None:
    singles(player, opponent)
    make_private(player)
    make_private(opponent)

    response = h2h(signed_in(player.account), player.public_code, opponent.public_code)

    assert response.status_code == 200
    assert response.json() == {
        "code": player.public_code,
        "opponent": {
            "code": opponent.public_code,
            "display_name": opponent.display_name,
        },
        "overall": record(1, 1, 0),
        "singles": record(1, 1, 0),
        "doubles": ZERO,
    }


def test_the_opponent_sees_it_from_the_players_side(
    player: Player, opponent: Player
) -> None:
    singles(player, opponent)
    make_private(player)
    make_private(opponent)

    response = h2h(
        signed_in(opponent.account), player.public_code, opponent.public_code
    )

    assert response.status_code == 200
    assert response.json()["overall"] == record(1, 1, 0)


@pytest.mark.parametrize("viewer_is_player", [True, False])
def test_one_of_the_two_gets_404_when_the_other_is_inactive(
    player: Player, opponent: Player, viewer_is_player: bool
) -> None:
    singles(player, opponent)
    viewer, other = (player, opponent) if viewer_is_player else (opponent, player)
    deactivate(other)

    response = h2h(signed_in(viewer.account), player.public_code, opponent.public_code)

    assert response.status_code == 404
    assert response.json() == NOT_FOUND


def test_another_account_sees_it_with_all_four_settings_signed_in(
    player: Player, opponent: Player
) -> None:
    singles(player, opponent)

    own = h2h(signed_in(player.account), player.public_code, opponent.public_code)
    other = h2h(
        signed_in(UserFactory.create()), player.public_code, opponent.public_code
    )

    assert other.status_code == 200
    assert other.json() == own.json()


@pytest.mark.parametrize("whose", ["player", "opponent"])
@pytest.mark.parametrize("setting", SETTINGS)
def test_another_account_gets_404_when_any_setting_is_private(
    player: Player, opponent: Player, whose: str, setting: str
) -> None:
    singles(player, opponent)
    make_private(player if whose == "player" else opponent, setting)

    response = h2h(
        signed_in(UserFactory.create()), player.public_code, opponent.public_code
    )

    assert response.status_code == 404
    assert response.json() == NOT_FOUND


@pytest.mark.parametrize("whose", ["player", "opponent"])
def test_another_account_gets_404_when_either_account_is_inactive(
    player: Player, opponent: Player, whose: str
) -> None:
    singles(player, opponent)
    deactivate(player if whose == "player" else opponent)

    response = h2h(
        signed_in(UserFactory.create()), player.public_code, opponent.public_code
    )

    assert response.status_code == 404
    assert response.json() == NOT_FOUND


def test_unknown_and_malformed_codes_get_the_same_404(
    player: Player, opponent: Player
) -> None:
    viewer = signed_in(player.account)
    minor = PlayerFactory.create(minor=True)
    singles(minor, opponent)
    other = signed_in(UserFactory.create())

    unknown = h2h(viewer, player.public_code, generate(CodeType.PLAYER))
    answers = [
        h2h(viewer, generate(CodeType.PLAYER), player.public_code),
        h2h(viewer, player.public_code, "not-a-code"),
        h2h(viewer, "not-a-code", player.public_code),
        h2h(viewer, player.public_code, generate(CodeType.MATCH)),
        h2h(other, minor.public_code, opponent.public_code),
        h2h(other, opponent.public_code, minor.public_code),
    ]

    assert unknown.status_code == 404
    assert unknown.json() == NOT_FOUND
    for response in answers:
        assert response.status_code == 404
        assert response.json() == unknown.json()


@pytest.mark.parametrize("viewer_is_player", [True, False])
def test_the_same_code_twice_gives_zero_records(
    player: Player, opponent: Player, viewer_is_player: bool
) -> None:
    singles(player, opponent)
    viewer = player.account if viewer_is_player else UserFactory.create()

    response = h2h(signed_in(viewer), player.public_code, player.public_code)

    assert response.status_code == 200
    body = response.json()
    assert body["opponent"]["code"] == player.public_code
    assert body["overall"] == body["singles"] == body["doubles"] == ZERO


# What it holds


def test_singles_and_doubles_split_and_overall_is_their_sum(
    player: Player, opponent: Player
) -> None:
    singles(player, opponent, WON)
    singles(player, opponent, LOST)
    # From team B: the player's side still counts.
    saved_match(
        match_format=MatchFormat.SINGLES,
        players={Team.A: [opponent], Team.B: [player]},
        games=LOST,
    )
    doubles(player, opponent, WON)
    doubles(player, opponent, TIED)
    doubles(player, opponent, ())

    body = h2h(
        signed_in(player.account), player.public_code, opponent.public_code
    ).json()

    assert body["singles"] == record(3, 2, 1)
    assert body["doubles"] == record(3, 1, 0)
    assert body["overall"] == record(6, 3, 1)


def test_matches_as_partners_do_not_count(player: Player, opponent: Player) -> None:
    saved_match(
        players={
            Team.A: [player, opponent],
            Team.B: [PlayerFactory.create(), PlayerFactory.create()],
        }
    )
    singles(player, PlayerFactory.create())

    body = h2h(
        signed_in(player.account), player.public_code, opponent.public_code
    ).json()

    assert body["overall"] == ZERO


@pytest.mark.parametrize(
    "status", [MatchStatus.PENDING, MatchStatus.DISPUTED, MatchStatus.VOIDED]
)
def test_a_match_that_is_not_confirmed_does_not_count(
    player: Player, opponent: Player, status: str
) -> None:
    singles(player, opponent, status=status)

    body = h2h(
        signed_in(player.account), player.public_code, opponent.public_code
    ).json()

    assert body["overall"] == ZERO


def test_a_held_match_does_not_count(player: Player, opponent: Player) -> None:
    held, _ = saved_match(
        match_format=MatchFormat.SINGLES,
        players={Team.A: [player], Team.B: [opponent]},
    )
    other, _ = saved_match(match_format=MatchFormat.SINGLES, status=MatchStatus.PENDING)
    MatchFlag.objects.create(
        match=other, reason=FlagReason.POSSIBLE_DUPLICATE, duplicate_of=held
    )

    body = h2h(
        signed_in(player.account), player.public_code, opponent.public_code
    ).json()

    assert body["overall"] == ZERO


def test_every_doubles_category_folds_into_doubles(
    player: Player, opponent: Player
) -> None:
    for rating_format in RatingFormat:
        if rating_format != RatingFormat.SINGLES:
            doubles(player, opponent, rating_format=rating_format)

    response = h2h(
        signed_in(UserFactory.create()), player.public_code, opponent.public_code
    )

    body = response.json()
    assert set(body) == {"code", "opponent", "overall", "singles", "doubles"}
    assert body["doubles"] == record(4, 4, 0)
    text = response.content.decode()
    for category in ("mixed_doubles", "doubles_men", "doubles_women"):
        assert category not in text


# The service


def test_a_match_with_no_game_is_played_but_neither_won_nor_lost(
    player: Player, opponent: Player
) -> None:
    singles(player, opponent, ())
    doubles(player, opponent, ())

    no_score = RecordCounts(matches_played=1, wins=0, losses=0)
    assert head_to_head(player, opponent) == HeadToHead(
        overall=RecordCounts(matches_played=2, wins=0, losses=0),
        singles=no_score,
        doubles=no_score,
    )


def test_head_to_head_returns_the_three_records(
    player: Player, opponent: Player
) -> None:
    singles(player, opponent, LOST)
    doubles(player, opponent, WON)

    assert head_to_head(player, opponent) == HeadToHead(
        overall=RecordCounts(matches_played=2, wins=1, losses=1),
        singles=RecordCounts(matches_played=1, wins=0, losses=1),
        doubles=RecordCounts(matches_played=1, wins=1, losses=0),
    )


def test_head_to_head_takes_one_query_however_many_matches(
    player: Player,
    opponent: Player,
    django_assert_num_queries: DjangoAssertNumQueries,
) -> None:
    for _ in range(3):
        singles(player, opponent)
        doubles(player, opponent, LOST)

    with django_assert_num_queries(1):
        found = head_to_head(player, opponent)

    assert found.overall.matches_played == 6


def test_the_request_takes_the_same_queries_however_many_matches(
    player: Player, opponent: Player
) -> None:
    client = signed_in(UserFactory.create())
    singles(player, opponent)
    h2h(client, player.public_code, opponent.public_code)
    with CaptureQueriesContext(connection) as few:
        h2h(client, player.public_code, opponent.public_code)
    for _ in range(3):
        singles(player, opponent, LOST)
        doubles(player, opponent)

    with CaptureQueriesContext(connection) as many:
        body = h2h(client, player.public_code, opponent.public_code).json()

    assert body["overall"]["matches_played"] == 7
    assert len(many.captured_queries) == len(few.captured_queries)
