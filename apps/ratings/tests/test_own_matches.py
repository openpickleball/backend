"""The read that lists a player's own stored match values (#55, #731).

``apps.ratings.peaks`` is the other reader of the same rows (#174): a peak
counts every match, also one with a hidden player, or it would be too low,
and it returns nothing about the other players.

``own_stored_matches()`` gives a player's counted matches in singles or
doubles with what the engine stored for each, from the player's side, and
``with_team_ratings()`` adds both teams' ratings at match time, and
``own_rating()`` reads the player's own. Made-up data only.
"""

from collections.abc import Mapping
from datetime import date, timedelta
from typing import Any

import pytest
from django.db.models import Q
from pytest_django import DjangoAssertNumQueries

from apps.matches.models import Match, MatchFormat, MatchStatus, RatingFormat, Team
from apps.matches.tests.factories import raw_update
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory
from apps.ratings.models import MatchUpdate, RatingReplay
from apps.ratings.own_matches import (
    MatchPlayer,
    TeamRating,
    own_rating,
    own_stored_matches,
    with_team_ratings,
)
from apps.ratings.stats import Outcome
from apps.ratings.tests.builders import THREE_GAMES, saved_match
from apps.ratings.tests.factories import make_replay

pytestmark = pytest.mark.django_db

DAY = date(2026, 6, 1)
ONE_DAY = timedelta(days=1)


@pytest.fixture
def me() -> Player:
    return PlayerFactory.create()


@pytest.fixture
def replay() -> RatingReplay:
    return make_replay()


def doubles(
    me: Player,
    *,
    team: Team = Team.A,
    others: list[Player] | None = None,
    on: date = DAY,
    **values: Any,
) -> tuple[Match, Player, list[Player]]:
    """A doubles match of ``me``, with their partner and the opponents."""
    partner, *opponents = others or [PlayerFactory.create() for _ in range(3)]
    other = Team.B if team == Team.A else Team.A
    match, _ = saved_match(
        players={team: [me, partner], other: opponents}, played_on=on, **values
    )
    return match, partner, opponents


def store(
    match: Match,
    replay: RatingReplay | None,
    values: Mapping[Player, tuple[float, float]] | None = None,
    *,
    rating_format: str = RatingFormat.DOUBLES,
    **fields: Any,
) -> None:
    """Store an update of ``match``: each player's rating before it and
    reliability after it."""
    chosen: dict[str, Any] = {
        "expected_a": 0.75,
        "actual_a": 0.5,
        "win_probability_a": 0.75,
        **fields,
    }
    MatchUpdate(
        match=match,
        replay=replay,
        rating_format=rating_format,
        players={
            player.public_code: {
                "rating_before": rating,
                "rating_after": rating + 0.5,
                "delta": 0.5,
                "reliability_after": reliability,
            }
            for player, (rating, reliability) in (values or {}).items()
        },
        **chosen,
    ).save()


# The stored values


def test_every_value_is_from_the_players_own_side(
    me: Player, replay: RatingReplay
) -> None:
    on_a, _, _ = doubles(me)
    on_b, _, _ = doubles(me, team=Team.B, on=DAY + ONE_DAY)
    store(on_a, replay)
    store(on_b, None)

    first, second = own_stored_matches(me, me.account, MatchFormat.DOUBLES).matches

    # Team A won, 2 games to 1.
    assert (first.code, first.played_on) == (on_a.public_code, DAY)
    assert (first.team, first.result) == (Team.A, Outcome.WIN)
    assert (first.expected_share, first.actual_share) == (0.75, 0.5)
    assert (first.win_chance, first.provisional) == (0.75, False)
    assert second.code == on_b.public_code
    assert (second.team, second.result) == (Team.B, Outcome.LOSS)
    assert (second.expected_share, second.actual_share) == (0.25, 0.5)
    assert (second.win_chance, second.provisional) == (0.25, True)


@pytest.mark.parametrize("team", list(Team))
def test_a_match_without_a_stored_chance_has_none(
    me: Player, replay: RatingReplay, team: Team
) -> None:
    match, _, _ = doubles(me, team=team)
    store(match, replay, win_probability_a=None)

    [found] = own_stored_matches(me, me.account, MatchFormat.DOUBLES).matches

    assert found.win_chance is None


def test_several_games_repeat_no_match_and_drop_none(
    me: Player, replay: RatingReplay
) -> None:
    """Some matches have a row and some do not, all with several games."""
    listed = []
    for number in range(6):
        match, _, _ = doubles(me, on=DAY + number * ONE_DAY, games=THREE_GAMES)
        if number % 2:
            store(match, replay)
            store(match, replay, rating_format=RatingFormat.MIXED_DOUBLES)
            listed.append(match.public_code)

    found = own_stored_matches(me, me.account, MatchFormat.DOUBLES)

    assert [match.code for match in found.matches] == listed
    assert found.left_out == 3


@pytest.mark.parametrize(
    ("games", "result"),
    [
        (((11, 5), (5, 11)), Outcome.NEITHER),
        (((11, 5), (11, 5)), Outcome.WIN),
        (((5, 11), (11, 5), (5, 11)), Outcome.LOSS),
    ],
)
def test_the_result_goes_by_games_won(
    me: Player,
    replay: RatingReplay,
    games: tuple[tuple[int, int], ...],
    result: Outcome,
) -> None:
    match, _, _ = doubles(me, games=games)
    store(match, replay)

    [found] = own_stored_matches(me, me.account, MatchFormat.DOUBLES).matches

    assert found.result == result


@pytest.mark.parametrize("hidden", [0, 1, 2])
def test_a_match_with_a_hidden_player_is_only_counted(
    me: Player, replay: RatingReplay, hidden: int
) -> None:
    """The partner, or either opponent."""
    others = [PlayerFactory.create() for _ in range(3)]
    match, _, _ = doubles(me, others=others)
    store(match, replay)
    assert own_stored_matches(me, me.account, MatchFormat.DOUBLES).left_out == 0
    account = others[hidden].account
    account.is_active = False
    account.save(update_fields=["is_active"])

    found = own_stored_matches(me, me.account, MatchFormat.DOUBLES)

    assert (found.matches, found.left_out) == ([], 1)


def test_which_selects_matches_by_their_own_columns(
    me: Player, replay: RatingReplay
) -> None:
    for number in range(3):
        match, _, _ = doubles(me, on=DAY + number * ONE_DAY)
        if number:
            store(match, replay)

    found = own_stored_matches(
        me, me.account, MatchFormat.DOUBLES, Q(match__played_on__lte=DAY + ONE_DAY)
    )

    assert [match.played_on for match in found.matches] == [DAY + ONE_DAY]
    assert found.left_out == 1


def test_a_match_that_does_not_count_or_of_another_player_is_nowhere(
    me: Player, replay: RatingReplay
) -> None:
    voided, _, _ = doubles(me)
    store(voided, replay)
    raw_update(voided, status=MatchStatus.VOIDED)
    other: Player = PlayerFactory.create()
    theirs, _, _ = doubles(other)
    store(theirs, replay)

    found = own_stored_matches(me, me.account, MatchFormat.DOUBLES)

    assert (found.matches, found.left_out) == ([], 0)


def test_the_read_takes_one_query(
    me: Player, replay: RatingReplay, django_assert_num_queries: DjangoAssertNumQueries
) -> None:
    for number in range(4):
        match, _, _ = doubles(me, on=DAY + number * ONE_DAY)
        store(match, replay)

    with django_assert_num_queries(1):
        found = own_stored_matches(me, me.account, MatchFormat.DOUBLES)

    assert len(found.matches) == 4


# The team ratings


@pytest.mark.parametrize("team", list(Team))
def test_each_teams_rating_is_the_mean_of_its_players(
    me: Player, replay: RatingReplay, team: Team
) -> None:
    match, partner, (first, second) = doubles(me, team=team)
    store(
        match,
        replay,
        # Not in team order: the JSON's order says nothing.
        {second: (4.5, 40.0), me: (3.0, 80.0), first: (4.0, 20.0), partner: (3.5, 60)},
    )
    stored = own_stored_matches(me, me.account, MatchFormat.DOUBLES)

    [found] = with_team_ratings(stored.matches)

    assert found.stored == stored.matches[0]
    assert found.own_team == TeamRating(rating=3.25, reliability=70.0)
    assert found.opposing_team == TeamRating(rating=4.25, reliability=30.0)
    assert found.opponents == [
        MatchPlayer(code=first.public_code, display_name=first.display_name),
        MatchPlayer(code=second.public_code, display_name=second.display_name),
    ]


def test_a_singles_team_is_one_player(me: Player, replay: RatingReplay) -> None:
    rival: Player = PlayerFactory.create()
    match, _ = saved_match(
        match_format=MatchFormat.SINGLES,
        players={Team.A: [rival], Team.B: [me]},
        played_on=DAY,
    )
    store(
        match,
        replay,
        {me: (3.1, 80.0), rival: (4.1, 20.0)},
        rating_format=RatingFormat.SINGLES,
    )
    stored = own_stored_matches(me, me.account, MatchFormat.SINGLES)

    [found] = with_team_ratings(stored.matches)

    assert found.own_team == TeamRating(rating=3.1, reliability=80.0)
    assert found.opposing_team == TeamRating(rating=4.1, reliability=20.0)
    assert [opponent.code for opponent in found.opponents] == [rival.public_code]


def test_team_ratings_take_one_more_query_and_none_with_no_match(
    me: Player, replay: RatingReplay, django_assert_num_queries: DjangoAssertNumQueries
) -> None:
    empty = own_stored_matches(me, me.account, MatchFormat.DOUBLES)
    with django_assert_num_queries(0):
        assert with_team_ratings(empty.matches) == []

    others = [PlayerFactory.create() for _ in range(3)]
    ratings = {player: (3.0, 50.0) for player in (me, *others)}
    for number in range(4):
        match, _, _ = doubles(me, others=others, on=DAY + number * ONE_DAY)
        store(match, replay, ratings)
    stored = own_stored_matches(me, me.account, MatchFormat.DOUBLES)

    with django_assert_num_queries(1):
        found = with_team_ratings(stored.matches)

    assert [match.stored.code for match in found] == [m.code for m in stored.matches]


# The player's own rating


@pytest.mark.parametrize("team", list(Team))
def test_the_own_rating_is_the_players_and_not_the_teams(
    me: Player, replay: RatingReplay, team: Team
) -> None:
    match, partner, (first, second) = doubles(me, team=team)
    store(
        match,
        replay,
        {partner: (3.5, 60), first: (4.0, 20.0), me: (3.0, 80.0), second: (4.5, 40.0)},
    )
    [stored] = own_stored_matches(me, me.account, MatchFormat.DOUBLES).matches

    assert own_rating(stored, me) == TeamRating(rating=3.0, reliability=80.0)


@pytest.mark.parametrize("team", list(Team))
def test_the_own_rating_in_singles(
    me: Player, replay: RatingReplay, team: Team
) -> None:
    rival: Player = PlayerFactory.create()
    other = Team.B if team == Team.A else Team.A
    match, _ = saved_match(
        match_format=MatchFormat.SINGLES,
        players={team: [me], other: [rival]},
        played_on=DAY,
    )
    store(
        match,
        replay,
        {rival: (4.1, 20.0), me: (3.1, 80.0)},
        rating_format=RatingFormat.SINGLES,
    )
    [stored] = own_stored_matches(me, me.account, MatchFormat.SINGLES).matches

    assert own_rating(stored, me) == TeamRating(rating=3.1, reliability=80.0)
