"""A player's stats at /api/v1/players/{code}/stats (issue #359).

Sign-in is required. The player's own Account always sees them. Another
Account sees them only while the player's ``stats_visibility`` is
``signed_in`` and the player's Account is active
(``PlayerPrivacy.visible_to``). A viewer they are hidden from gets the
same 404 as an unknown or malformed code.

Stats count counted matches only (``Match.objects.counted()``), keyed by
rating format like ratings: a doubles match counts under its own rating
format and under overall ``doubles``, once when its rating format is
``doubles``. They are plain counts, sums, and means of stored game
scores, and means of other players' stored current ratings, never a
rating the viewer may not see. Made-up data only.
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
from apps.players.models import Player, Visibility
from apps.players.services import update_privacy
from apps.players.tests.factories import PlayerFactory
from apps.public_ids.codes import CodeType, generate
from apps.ratings.stats import FormatStats, player_stats
from apps.ratings.tests.builders import saved_match
from apps.ratings.tests.factories import make_state

pytestmark = pytest.mark.django_db

NOT_FOUND = {"code": "not_found", "message": "Not found.", "errors": []}
STATS_KEYS = {
    "matches_played",
    "wins",
    "losses",
    "games_played",
    "points_won",
    "points_lost",
    "average_points_won_per_game",
    "average_points_lost_per_game",
    "points_won_percentage",
    "average_partner_rating",
    "average_opponent_rating",
    "average_partner_reliability",
    "average_opponent_reliability",
    "demonstration",
}


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    # The per-Account throttle's counters live in the cache.
    cache.clear()
    yield
    cache.clear()


def stats(client: Client, code: str) -> Any:
    return client.get(f"/api/v1/players/{code}/stats")


def signed_in(account: Any) -> Client:
    client = Client()
    client.force_login(account)
    return client


def set_stats_visibility(player: Player, level: str) -> None:
    update_privacy(
        player=player, actor=player.account, changes={"stats_visibility": level}
    )


def deactivate(player: Player) -> None:
    account = player.account
    account.is_active = False
    account.save(update_fields=["is_active"])


def singles(player: Player, other: Player, games: Any, **extra: Any) -> None:
    """A singles match with ``player`` on team A."""
    saved_match(
        match_format=MatchFormat.SINGLES,
        players={Team.A: [player], Team.B: [other]},
        games=games,
        **extra,
    )


@pytest.fixture
def player() -> Player:
    return PlayerFactory.create()


@pytest.fixture
def opponent() -> Player:
    return PlayerFactory.create()


# Who may see them


def test_a_signed_out_request_gets_401(player: Player) -> None:
    response = stats(Client(), player.public_code)

    assert response.status_code == 401
    assert response.json()["code"] == "unauthorized"


def test_the_player_sees_their_own_even_when_private(
    player: Player, opponent: Player
) -> None:
    singles(player, opponent, ((11, 5),))
    set_stats_visibility(player, Visibility.PRIVATE)

    response = stats(signed_in(player.account), player.public_code)

    assert response.status_code == 200
    assert response.json()["stats"]["singles"]["matches_played"] == 1


def test_another_account_sees_them_at_signed_in(
    player: Player, opponent: Player
) -> None:
    singles(player, opponent, ((11, 5),))

    own = stats(signed_in(player.account), player.public_code).json()
    other = stats(signed_in(UserFactory.create()), player.public_code)

    assert other.status_code == 200
    assert other.json() == own


def test_hidden_unknown_and_malformed_codes_get_the_same_404(
    opponent: Player,
) -> None:
    viewer = signed_in(UserFactory.create())
    private = PlayerFactory.create()
    singles(private, opponent, ((11, 5),))
    set_stats_visibility(private, Visibility.PRIVATE)
    inactive = PlayerFactory.create()
    singles(inactive, opponent, ((11, 5),))
    deactivate(inactive)
    minor = PlayerFactory.create(minor=True)
    singles(minor, opponent, ((11, 5),))

    unknown = stats(viewer, generate(CodeType.PLAYER))
    answers = [
        stats(viewer, private.public_code),
        stats(viewer, inactive.public_code),
        stats(viewer, minor.public_code),
        stats(viewer, "not-a-code"),
        stats(viewer, generate(CodeType.MATCH)),
    ]

    assert unknown.status_code == 404
    assert unknown.json() == NOT_FOUND
    for response in answers:
        assert response.status_code == 404
        assert response.json() == unknown.json()


def test_a_minor_sees_their_own(opponent: Player) -> None:
    minor = PlayerFactory.create(minor=True)
    singles(minor, opponent, ((11, 5),))

    response = stats(signed_in(minor.account), minor.public_code)

    assert response.status_code == 200
    assert response.json()["stats"]["singles"]["wins"] == 1


# What they hold


def test_a_player_with_no_counted_match_gets_empty_stats(player: Player) -> None:
    response = stats(signed_in(player.account), player.public_code)

    assert response.status_code == 200
    assert response.json() == {
        "code": player.public_code,
        "demonstration": True,
        "stats": {},
    }


@pytest.mark.parametrize(
    "status", [MatchStatus.PENDING, MatchStatus.DISPUTED, MatchStatus.VOIDED]
)
def test_a_match_that_is_not_confirmed_does_not_count(
    player: Player, opponent: Player, status: str
) -> None:
    singles(player, opponent, ((11, 5),), status=status)

    body = stats(signed_in(player.account), player.public_code).json()

    assert body["stats"] == {}


def test_a_held_match_does_not_count(player: Player, opponent: Player) -> None:
    held, _ = saved_match(
        match_format=MatchFormat.SINGLES,
        players={Team.A: [player], Team.B: [opponent]},
        games=((11, 5),),
    )
    other, _ = saved_match(match_format=MatchFormat.SINGLES, status=MatchStatus.PENDING)
    MatchFlag.objects.create(
        match=other, reason=FlagReason.POSSIBLE_DUPLICATE, duplicate_of=held
    )

    body = stats(signed_in(player.account), player.public_code).json()

    assert body["stats"] == {}


def test_singles_wins_losses_games_and_points(player: Player, opponent: Player) -> None:
    # Won 2 games to 1, 30 points to 25.
    singles(player, opponent, ((11, 5), (8, 11), (11, 9)))
    # Lost 0 games to 1, 4 points to 11, from team B.
    saved_match(
        match_format=MatchFormat.SINGLES,
        players={Team.A: [opponent], Team.B: [player]},
        games=((11, 4),),
    )

    body = stats(signed_in(player.account), player.public_code).json()

    assert body["code"] == player.public_code
    assert body["demonstration"] is True
    assert set(body["stats"]) == {"singles"}
    found = body["stats"]["singles"]
    assert set(found) == STATS_KEYS
    assert found == {
        "matches_played": 2,
        "wins": 1,
        "losses": 1,
        "games_played": 4,
        "points_won": 34,
        "points_lost": 36,
        "average_points_won_per_game": pytest.approx(34 / 4),
        "average_points_lost_per_game": pytest.approx(36 / 4),
        "points_won_percentage": pytest.approx(100 * 34 / 70),
        "average_partner_rating": None,
        "average_opponent_rating": None,
        "average_partner_reliability": None,
        "average_opponent_reliability": None,
        "demonstration": True,
    }


def test_a_singles_opponent_rating_is_not_averaged(
    player: Player, opponent: Player
) -> None:
    make_state(opponent, rating_format=RatingFormat.SINGLES, rating=4.0)
    singles(player, opponent, ((11, 5),))

    found = stats(signed_in(player.account), player.public_code).json()["stats"]

    assert found["singles"]["average_opponent_rating"] is None


def test_a_doubles_match_counts_under_its_format_and_overall_doubles() -> None:
    _, teams = saved_match(rating_format=RatingFormat.MIXED_DOUBLES)
    subject = teams[Team.A][0]
    saved_match(
        rating_format=RatingFormat.MIXED_DOUBLES,
        players={
            Team.A: [PlayerFactory.create(), PlayerFactory.create()],
            Team.B: [subject, PlayerFactory.create()],
        },
        games=((11, 3),),
    )

    found = stats(signed_in(subject.account), subject.public_code).json()["stats"]

    assert set(found) == {"doubles", "mixed_doubles"}
    assert found["doubles"] == found["mixed_doubles"]
    assert found["doubles"]["matches_played"] == 2
    assert found["doubles"]["games_played"] == 4
    assert found["doubles"]["wins"] == 1
    assert found["doubles"]["losses"] == 1


def test_doubles_points_are_from_the_players_side() -> None:
    # Team A wins 2 games to 1, 30 points to 25.
    _, teams = saved_match()

    found = {
        side: stats(
            signed_in(teams[side][1].account), teams[side][1].public_code
        ).json()["stats"]["mixed_doubles"]
        for side in Team
    }

    assert found[Team.A]["wins"] == 1
    assert found[Team.A]["losses"] == 0
    assert found[Team.A]["points_won"] == 30
    assert found[Team.A]["points_lost"] == 25
    assert found[Team.B]["wins"] == 0
    assert found[Team.B]["losses"] == 1
    assert found[Team.B]["points_won"] == 25
    assert found[Team.B]["points_lost"] == 30
    assert found[Team.B]["games_played"] == 3


def test_a_doubles_format_match_counts_once(player: Player) -> None:
    saved_match(
        rating_format=RatingFormat.DOUBLES,
        players={
            Team.A: [player, PlayerFactory.create()],
            Team.B: [PlayerFactory.create(), PlayerFactory.create()],
        },
    )

    found = stats(signed_in(player.account), player.public_code).json()["stats"]

    assert set(found) == {"doubles"}
    assert found["doubles"]["matches_played"] == 1
    assert found["doubles"]["games_played"] == 3


# Partner and opponent ratings


@pytest.fixture
def lineup(player: Player) -> dict[str, Player]:
    """One mixed doubles match: ``player`` and ``partner`` against two others."""
    others = {
        "partner": PlayerFactory.create(),
        "first": PlayerFactory.create(),
        "second": PlayerFactory.create(),
    }
    saved_match(
        players={
            Team.A: [player, others["partner"]],
            Team.B: [others["first"], others["second"]],
        },
        rating_format=RatingFormat.MIXED_DOUBLES,
    )
    return others


def test_partner_and_opponent_ratings_are_plain_means_per_format(
    player: Player, lineup: dict[str, Player]
) -> None:
    make_state(lineup["partner"], rating_format=RatingFormat.MIXED_DOUBLES, rating=3.5)
    make_state(lineup["partner"], rating_format=RatingFormat.DOUBLES, rating=3.6)
    make_state(lineup["first"], rating_format=RatingFormat.MIXED_DOUBLES, rating=4.0)
    make_state(lineup["first"], rating_format=RatingFormat.DOUBLES, rating=4.2)
    # No overall doubles rating: left out of that mean.
    make_state(lineup["second"], rating_format=RatingFormat.MIXED_DOUBLES, rating=3.2)

    found = stats(signed_in(player.account), player.public_code).json()["stats"]

    assert found["mixed_doubles"]["average_partner_rating"] == pytest.approx(3.5)
    assert found["mixed_doubles"]["average_opponent_rating"] == pytest.approx(
        (4.0 + 3.2) / 2
    )
    assert found["doubles"]["average_partner_rating"] == pytest.approx(3.6)
    assert found["doubles"]["average_opponent_rating"] == pytest.approx(4.2)


def test_the_means_are_over_every_counted_match(player: Player) -> None:
    partner = PlayerFactory.create()
    make_state(partner, rating_format=RatingFormat.DOUBLES, rating=3.0)
    other = PlayerFactory.create()
    make_state(other, rating_format=RatingFormat.DOUBLES, rating=5.0)
    for _ in range(2):
        saved_match(
            rating_format=RatingFormat.DOUBLES,
            players={
                Team.A: [player, partner],
                Team.B: [PlayerFactory.create(), PlayerFactory.create()],
            },
        )
    saved_match(
        rating_format=RatingFormat.DOUBLES,
        players={
            Team.A: [player, other],
            Team.B: [PlayerFactory.create(), PlayerFactory.create()],
        },
    )

    found = stats(signed_in(player.account), player.public_code).json()["stats"]

    assert found["doubles"]["average_partner_rating"] == pytest.approx(
        (3.0 + 3.0 + 5.0) / 3
    )


def test_no_rating_to_average_gives_null(
    player: Player, lineup: dict[str, Player]
) -> None:
    found = stats(signed_in(player.account), player.public_code).json()["stats"]

    for key in ("mixed_doubles", "doubles"):
        assert found[key]["average_partner_rating"] is None
        assert found[key]["average_opponent_rating"] is None


def test_a_rating_the_viewer_may_not_see_is_left_out(player: Player) -> None:
    # A minor's current rating is shown to every signed-in Account (ADR
    # 0097); one whose Account is inactive is not.
    minor = PlayerFactory.create(minor=True)
    make_state(minor, rating_format=RatingFormat.DOUBLES, rating=2.5)
    inactive = PlayerFactory.create()
    make_state(inactive, rating_format=RatingFormat.DOUBLES, rating=4.5)
    shown = PlayerFactory.create()
    make_state(shown, rating_format=RatingFormat.DOUBLES, rating=3.75)
    saved_match(
        rating_format=RatingFormat.DOUBLES,
        players={Team.A: [player, minor], Team.B: [inactive, shown]},
    )
    deactivate(inactive)

    for viewer in (player.account, UserFactory.create()):
        found = stats(signed_in(viewer), player.public_code).json()["stats"]
        assert found["doubles"]["average_partner_rating"] == pytest.approx(2.5)
        assert found["doubles"]["average_opponent_rating"] == pytest.approx(3.75)


def test_the_viewers_own_rating_is_counted_even_when_private(player: Player) -> None:
    minor = PlayerFactory.create(minor=True)
    make_state(minor, rating_format=RatingFormat.DOUBLES, rating=2.5)
    saved_match(
        rating_format=RatingFormat.DOUBLES,
        players={
            Team.A: [player, minor],
            Team.B: [PlayerFactory.create(), PlayerFactory.create()],
        },
    )

    found = stats(signed_in(minor.account), player.public_code).json()["stats"]

    assert found["doubles"]["average_partner_rating"] == pytest.approx(2.5)


def test_an_uncounted_matchs_players_are_left_out(player: Player) -> None:
    partner = PlayerFactory.create()
    make_state(partner, rating_format=RatingFormat.DOUBLES, rating=3.0)
    saved_match(
        rating_format=RatingFormat.DOUBLES,
        players={
            Team.A: [player, PlayerFactory.create()],
            Team.B: [PlayerFactory.create(), PlayerFactory.create()],
        },
    )
    saved_match(
        rating_format=RatingFormat.DOUBLES,
        status=MatchStatus.VOIDED,
        players={
            Team.A: [player, partner],
            Team.B: [PlayerFactory.create(), PlayerFactory.create()],
        },
    )

    found = stats(signed_in(player.account), player.public_code).json()["stats"]

    assert found["doubles"]["matches_played"] == 1
    assert found["doubles"]["average_partner_rating"] is None


# Queries


def test_player_stats_takes_two_queries_however_many_matches(
    player: Player, django_assert_num_queries: DjangoAssertNumQueries
) -> None:
    viewer = UserFactory.create()
    for _ in range(4):
        saved_match(
            players={
                Team.A: [player, PlayerFactory.create()],
                Team.B: [PlayerFactory.create(), PlayerFactory.create()],
            }
        )
        singles(player, PlayerFactory.create(), ((11, 5), (11, 7)))

    with django_assert_num_queries(2):
        found = player_stats(player, viewer)

    assert found[RatingFormat.SINGLES].matches_played == 4


def test_the_request_takes_the_same_queries_however_many_matches(
    player: Player,
) -> None:
    client = signed_in(UserFactory.create())
    singles(player, PlayerFactory.create(), ((11, 5),))
    stats(client, player.public_code)
    with CaptureQueriesContext(connection) as one:
        stats(client, player.public_code)
    for _ in range(3):
        saved_match(
            players={
                Team.A: [player, PlayerFactory.create()],
                Team.B: [PlayerFactory.create(), PlayerFactory.create()],
            }
        )

    with CaptureQueriesContext(connection) as several:
        body = stats(client, player.public_code).json()

    assert body["stats"]["doubles"]["matches_played"] == 3
    assert len(several.captured_queries) == len(one.captured_queries)


def test_means_with_no_game_or_point_are_null() -> None:
    found = FormatStats(
        matches_played=1,
        wins=0,
        losses=0,
        games_played=0,
        points_won=0,
        points_lost=0,
        average_partner_rating=None,
        average_opponent_rating=None,
        average_partner_reliability=None,
        average_opponent_reliability=None,
    )

    assert found.average_points_won_per_game is None
    assert found.average_points_lost_per_game is None
    assert found.points_won_percentage is None
