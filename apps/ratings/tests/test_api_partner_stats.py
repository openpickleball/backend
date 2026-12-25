"""A player's partner records at /api/v1/players/{code}/stats/partners
(issue #56).

Sign-in is required. The player's own Account always sees them. Another
Account sees them only while the player's ``stats_visibility`` shows it
the player (the list names every partner, as the match history does,
which has no setting, ADR 0097). A viewer they are hidden from gets
the same 404 as an unknown or malformed code.

Only counted doubles matches count, with no split by rating format. A
partner whose Account is inactive has no code, and every such partner is
merged into one item, last: "Deleted player" when every one of their
Accounts was deleted, else "Inactive player" (ADR 0139). Only the player's
own answer has ``versus_expected`` (issue #732,
``test_partner_versus_expected.py``). Made-up data only.
"""

from collections.abc import Iterator
from typing import Any

import pytest
from django.core.cache import cache
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from pytest_django import DjangoAssertNumQueries

from apps.accounts.deletion import DELETED_EMAIL_DOMAIN, delete_account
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
from apps.ratings.records import PartnerRecord, RecordCounts, partner_records
from apps.ratings.tests.builders import saved_match

pytestmark = pytest.mark.django_db

NOT_FOUND = {"code": "not_found", "message": "Not found.", "errors": []}
WON = ((11, 5), (11, 7))
LOST = ((5, 11), (7, 11))
TIED = ((11, 5), (5, 11))


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    # The per-Account throttle's counters live in the cache.
    cache.clear()
    yield
    cache.clear()


def partners(client: Client, code: str) -> Any:
    return client.get(f"/api/v1/players/{code}/stats/partners")


def signed_in(account: Any) -> Client:
    client = Client()
    client.force_login(account)
    return client


def set_privacy(player: Player, **changes: str) -> None:
    update_privacy(player=player, actor=player.account, changes=changes)


def deactivate(player: Player) -> None:
    account = player.account
    account.is_active = False
    account.save(update_fields=["is_active"])


def doubles(
    player: Player,
    partner: Player,
    games: Any = WON,
    *,
    on: Team = Team.A,
    **extra: Any,
) -> None:
    """A doubles match with ``player`` and ``partner`` on team ``on``."""
    other = Team.B if on == Team.A else Team.A
    saved_match(
        players={
            on: [player, partner],
            other: [PlayerFactory.create(), PlayerFactory.create()],
        },
        games=games,
        **extra,
    )


def item(partner: Player, played: int, wins: int, losses: int) -> dict[str, Any]:
    return {
        "partner": {"code": partner.public_code, "display_name": partner.display_name},
        "matches_played": played,
        "wins": wins,
        "losses": losses,
    }


def own_item(partner: Player, played: int, wins: int, losses: int) -> dict[str, Any]:
    """The player's own item, with no stored match values to compare
    (``test_partner_versus_expected.py`` has the rest)."""
    return {
        **item(partner, played, wins, losses),
        "versus_expected": {
            "matches_compared": 0,
            "matches_left_out": played,
            "minimum": 5,
            "needed": 5,
            "average_difference": None,
            "provisional": False,
            "demonstration": True,
        },
    }


@pytest.fixture
def player() -> Player:
    return PlayerFactory.create()


@pytest.fixture
def partner() -> Player:
    return PlayerFactory.create()


# Who may see them


def test_a_signed_out_request_gets_401(player: Player) -> None:
    response = partners(Client(), player.public_code)

    assert response.status_code == 401
    assert response.json()["code"] == "unauthorized"


def test_the_player_sees_their_own_with_stats_private(
    player: Player, partner: Player
) -> None:
    doubles(player, partner)
    set_privacy(player, stats_visibility=Visibility.PRIVATE)
    PlayerPrivacy.objects.filter(player=player).update(
        match_history_visibility=Visibility.PRIVATE
    )

    response = partners(signed_in(player.account), player.public_code)

    assert response.status_code == 200
    assert response.json() == {
        "code": player.public_code,
        "partners": [own_item(partner, 1, 1, 0)],
    }


def test_another_account_sees_them_with_stats_signed_in(
    player: Player, partner: Player
) -> None:
    doubles(player, partner)

    other = partners(signed_in(UserFactory.create()), player.public_code)

    assert other.status_code == 200
    assert other.json() == {
        "code": player.public_code,
        "partners": [item(partner, 1, 1, 0)],
    }


def test_private_stats_hide_them_with_the_same_404(
    player: Player, partner: Player
) -> None:
    doubles(player, partner)
    set_privacy(player, stats_visibility=Visibility.PRIVATE)
    viewer = signed_in(UserFactory.create())

    response = partners(viewer, player.public_code)

    assert response.status_code == 404
    assert response.json() == NOT_FOUND


def test_hidden_unknown_and_malformed_codes_get_the_same_404(
    partner: Player,
) -> None:
    viewer = signed_in(UserFactory.create())
    inactive = PlayerFactory.create()
    doubles(inactive, partner)
    deactivate(inactive)
    minor = PlayerFactory.create(minor=True)
    doubles(minor, partner)

    unknown = partners(viewer, generate(CodeType.PLAYER))
    answers = [
        partners(viewer, inactive.public_code),
        partners(viewer, minor.public_code),
        partners(viewer, "not-a-code"),
        partners(viewer, generate(CodeType.MATCH)),
    ]

    assert unknown.status_code == 404
    assert unknown.json() == NOT_FOUND
    for response in answers:
        assert response.status_code == 404
        assert response.json() == unknown.json()


# What they hold


def test_a_player_with_no_counted_doubles_match_gets_an_empty_list(
    player: Player,
) -> None:
    response = partners(signed_in(player.account), player.public_code)

    assert response.status_code == 200
    assert response.json() == {"code": player.public_code, "partners": []}


def test_wins_losses_and_a_tie_from_either_team(
    player: Player, partner: Player
) -> None:
    doubles(player, partner, WON)
    doubles(player, partner, LOST, on=Team.B)
    doubles(player, partner, WON, on=Team.B)
    # Equal games won: played, but neither a win nor a loss.
    doubles(player, partner, TIED)
    doubles(player, partner, ())

    body = partners(signed_in(player.account), player.public_code).json()

    assert body["partners"] == [own_item(partner, 5, 2, 1)]


@pytest.mark.parametrize(
    "status", [MatchStatus.PENDING, MatchStatus.DISPUTED, MatchStatus.VOIDED]
)
def test_a_match_that_is_not_confirmed_does_not_count(
    player: Player, partner: Player, status: str
) -> None:
    doubles(player, partner, status=status)

    body = partners(signed_in(player.account), player.public_code).json()

    assert body["partners"] == []


def test_a_held_match_does_not_count(player: Player, partner: Player) -> None:
    held, _ = saved_match(
        players={
            Team.A: [player, partner],
            Team.B: [PlayerFactory.create(), PlayerFactory.create()],
        },
    )
    other, _ = saved_match(status=MatchStatus.PENDING)
    MatchFlag.objects.create(
        match=other, reason=FlagReason.POSSIBLE_DUPLICATE, duplicate_of=held
    )

    body = partners(signed_in(player.account), player.public_code).json()

    assert body["partners"] == []


def test_singles_and_opponents_are_not_partners(
    player: Player, partner: Player
) -> None:
    saved_match(
        match_format=MatchFormat.SINGLES,
        players={Team.A: [player], Team.B: [partner]},
    )
    opponents = [PlayerFactory.create(), PlayerFactory.create()]
    saved_match(players={Team.A: [player, partner], Team.B: opponents})

    body = partners(signed_in(player.account), player.public_code).json()

    assert body["partners"] == [own_item(partner, 1, 1, 0)]


@pytest.mark.parametrize("viewer_is_player", [True, False])
def test_every_rating_format_folds_into_one_record(
    player: Player, partner: Player, viewer_is_player: bool
) -> None:
    for rating_format in RatingFormat:
        if rating_format == RatingFormat.SINGLES:
            continue
        doubles(player, partner, rating_format=rating_format)
    viewer = player.account if viewer_is_player else UserFactory.create()

    response = partners(signed_in(viewer), player.public_code)

    expected = own_item if viewer_is_player else item
    assert response.json()["partners"] == [expected(partner, 4, 4, 0)]
    text = response.content.decode()
    for rating_format in RatingFormat:
        assert rating_format.value not in text
    assert "rating_format" not in text


def test_partners_are_ordered_by_matches_then_wins_then_code(
    player: Player,
) -> None:
    most, more_wins, fewer_wins = (PlayerFactory.create() for _ in range(3))
    tie_low, tie_high = sorted(
        (PlayerFactory.create(), PlayerFactory.create()),
        key=lambda found: found.public_code,
    )
    for games in (WON, LOST, LOST):
        doubles(player, most, games)
    for games in (WON, WON):
        doubles(player, more_wins, games)
    for games in (WON, LOST):
        doubles(player, fewer_wins, games)
    doubles(player, tie_high, WON)
    doubles(player, tie_low, WON)

    body = partners(signed_in(player.account), player.public_code).json()

    assert body["partners"] == [
        own_item(most, 3, 1, 2),
        own_item(more_wins, 2, 2, 0),
        own_item(fewer_wins, 2, 1, 1),
        own_item(tie_low, 1, 1, 0),
        own_item(tie_high, 1, 1, 0),
    ]


# Hidden players


def test_inactive_partners_merge_into_one_inactive_player_last(
    player: Player, partner: Player
) -> None:
    first, second = PlayerFactory.create(), PlayerFactory.create()
    for games in (WON, LOST, TIED):
        doubles(player, first, games)
    doubles(player, second, WON)
    doubles(player, partner, LOST)
    deactivate(first)
    deactivate(second)

    response = partners(signed_in(UserFactory.create()), player.public_code)

    assert response.json()["partners"] == [
        item(partner, 1, 0, 1),
        {
            "partner": {"code": None, "display_name": "Inactive player"},
            "matches_played": 4,
            "wins": 2,
            "losses": 1,
        },
    ]
    text = response.content.decode()
    for hidden in (first, second):
        assert hidden.public_code not in text


def test_deleted_partners_merge_into_one_deleted_player_last(
    player: Player, partner: Player
) -> None:
    first, second = PlayerFactory.create(), PlayerFactory.create()
    hidden = [
        value
        for gone in (first, second)
        for value in (gone.public_code, gone.display_name, gone.account.email)
    ]
    for games in (WON, LOST, TIED):
        doubles(player, first, games)
    doubles(player, second, WON)
    doubles(player, partner, LOST)
    for gone in (first, second):
        delete_account(gone.account, actor=gone.account)

    response = partners(signed_in(UserFactory.create()), player.public_code)

    assert response.json()["partners"] == [
        item(partner, 1, 0, 1),
        {
            "partner": {"code": None, "display_name": "Deleted player"},
            "matches_played": 4,
            "wins": 2,
            "losses": 1,
        },
    ]
    text = response.content.decode()
    for value in (*hidden, DELETED_EMAIL_DOMAIN):
        assert value not in text


@pytest.mark.parametrize(("deleted_matches", "inactive_matches"), [(2, 1), (1, 2)])
def test_deleted_and_inactive_partners_merge_into_one_inactive_player(
    player: Player, deleted_matches: int, inactive_matches: int
) -> None:
    deleted, inactive = PlayerFactory.create(), PlayerFactory.create()
    for _ in range(deleted_matches):
        doubles(player, deleted, WON)
    for _ in range(inactive_matches):
        doubles(player, inactive, LOST)
    delete_account(deleted.account, actor=deleted.account)
    deactivate(inactive)

    response = partners(signed_in(UserFactory.create()), player.public_code)

    assert response.json()["partners"] == [
        {
            "partner": {"code": None, "display_name": "Inactive player"},
            "matches_played": 3,
            "wins": deleted_matches,
            "losses": inactive_matches,
        },
    ]
    assert DELETED_EMAIL_DOMAIN not in response.content.decode()


def test_the_hidden_player_item_is_last_even_with_more_matches(
    player: Player, partner: Player
) -> None:
    hidden = PlayerFactory.create()
    for _ in range(3):
        doubles(player, hidden)
    doubles(player, partner, LOST)
    deactivate(hidden)

    body = partners(signed_in(player.account), player.public_code).json()

    assert [found["partner"]["code"] for found in body["partners"]] == [
        partner.public_code,
        None,
    ]


def test_the_viewer_sees_their_own_partner_item_by_code(
    player: Player, partner: Player
) -> None:
    doubles(player, partner)

    body = partners(signed_in(partner.account), player.public_code).json()

    assert body["partners"] == [item(partner, 1, 1, 0)]


# The service


def test_a_match_with_no_game_is_played_but_neither_won_nor_lost(
    player: Player, partner: Player
) -> None:
    doubles(player, partner, ())

    found = partner_records(player, player.account)

    assert [item.record for item in found] == [
        RecordCounts(matches_played=1, wins=0, losses=0)
    ]


def test_partner_records_returns_counts_per_partner(
    player: Player, partner: Player
) -> None:
    doubles(player, partner, WON)
    doubles(player, partner, TIED)

    found = partner_records(player, player.account)

    assert found == [
        PartnerRecord(
            code=partner.public_code,
            display_name=partner.display_name,
            record=RecordCounts(matches_played=2, wins=1, losses=0),
        )
    ]


def test_partner_records_takes_one_query_however_many_matches(
    player: Player, django_assert_num_queries: DjangoAssertNumQueries
) -> None:
    hidden = PlayerFactory.create()
    for _ in range(3):
        doubles(player, PlayerFactory.create())
        doubles(player, hidden)
    deactivate(hidden)

    with django_assert_num_queries(1):
        found = partner_records(player, player.account)

    assert len(found) == 4


def test_the_request_takes_the_same_queries_however_many_matches(
    player: Player,
) -> None:
    client = signed_in(UserFactory.create())
    doubles(player, PlayerFactory.create())
    partners(client, player.public_code)
    with CaptureQueriesContext(connection) as few:
        partners(client, player.public_code)
    for _ in range(3):
        doubles(player, PlayerFactory.create())
        doubles(player, PlayerFactory.create(), LOST)

    with CaptureQueriesContext(connection) as many:
        body = partners(client, player.public_code).json()

    assert len(body["partners"]) == 7
    assert len(many.captured_queries) == len(few.captured_queries)
