"""Two matches with the same teams, date, and scores both change ratings
(#712, ADR 0148). Made-up data only."""

from datetime import timedelta

import pytest

from apps.matches.models import Match, MatchType, RatingFormat, Team
from apps.matches.tests.repeat_builders import (
    S1,
    an_event,
    confirm_report,
    counted,
    direct_sender,
    event_sender,
    four_players,
    report,
)
from apps.players.models import Player
from apps.ratings.engine_adapter import counted_engine_matches, load_config, run_replay
from apps.ratings.engine_dataset import build_engine_dataset
from apps.ratings.models import RatingState
from apps.ratings.services import (
    LiveUpdateOutcome,
    recompute_ratings,
    replay_ratings,
    update_ratings_for_match,
)
from apps.ratings.tests.builders import PLAYED_ON, saved_match

pytestmark = pytest.mark.django_db


@pytest.fixture
def players() -> list[Player]:
    return four_players()


def _ratings(matches: list[Match]) -> dict[tuple[str, str], float]:
    """What a replay of the counted matches gives each player."""
    as_of = matches[0].played_on + timedelta(days=1)
    run = run_replay(counted_engine_matches(), as_of)
    return {(s.player_id, s.rating_format): s.rating for s in run.summaries}


def test_a_replay_rates_both(players: list[Player]) -> None:
    app = direct_sender()
    first = app.send(players, S1)
    once = _ratings([first])

    second = app.send(players, S1)
    twice = _ratings([first, second])

    assert counted() == 2
    assert set(once) == set(twice)
    assert all(twice[key] != once[key] for key in once)


def test_a_live_update_rates_both(players: list[Player]) -> None:
    app = event_sender(an_event())

    for _ in range(2):
        match = app.send(players, S1)
        assert update_ratings_for_match(match.pk) == LiveUpdateOutcome.UPDATED

    assert {state.matches_played for state in RatingState.objects.all()} == {2}


def test_both_of_two_reports_are_rated(players: list[Player]) -> None:
    first = confirm_report(report(players, S1), players)
    once = _ratings([first])
    named = [str(first.public_code)]
    second = confirm_report(report(players, S1, separate_from=named), players)

    twice = _ratings([first, second])

    assert counted() == 2
    assert all(twice[key] != once[key] for key in once)


def test_the_engine_settings_this_relies_on() -> None:
    """The engine must not drop the second of two equal matches itself. Its
    limit on self-reported repeats still applies, at half weight."""
    config = load_config()

    assert config.reject_content_duplicates is False
    assert config.self_reported_repeat_factor == 0.5
    assert config.self_reported_max_repeats == 4
    assert config.self_reported_repeat_window_days == 90


def test_the_engine_settings_a_refused_repeat_relies_on() -> None:
    """Why a live refusal for the repeat limit asks for no replay (ADR 0161):
    overall doubles counts every doubles match, and no rating gap can refuse
    an overall doubles update alone."""
    config = load_config()

    assert config.category_feeds_parent is True
    assert config.max_singles_rating_gap is None
    assert config.max_doubles_partner_gap is None


def _self_reported(
    players: list[Player], day: int, rating_format: str = RatingFormat.DOUBLES
) -> Match:
    """One of a run of confirmed self-reported matches, one a day."""
    match, _ = saved_match(
        players={Team.A: players[:2], Team.B: players[2:]},
        confirm=((Team.A, 0), (Team.B, 0)),
        played_on=PLAYED_ON + timedelta(days=day),
        rating_format=rating_format,
    )
    assert match.match_type == MatchType.SELF_REPORTED
    return match


def _doubles(players: list[Player]) -> list[tuple[float, int]]:
    """Each player's overall doubles rating and matches, in lineup order."""
    states = [
        RatingState.objects.get(player=player, rating_format=RatingFormat.DOUBLES)
        for player in players
    ]
    return [(state.rating, state.matches_played) for state in states]


def test_sending_the_newest_match_first_does_not_avoid_the_repeat_limit() -> None:
    limit = load_config().self_reported_max_repeats
    oldest_first, newest_first = four_players(), four_players()
    days = range(limit + 2)
    for day in days:
        update_ratings_for_match(_self_reported(oldest_first, day).pk)

    outcomes = [
        update_ratings_for_match(_self_reported(newest_first, day).pk)
        for day in reversed(days)
    ]

    # Every match but the first sent is dated before a counted one, so it
    # goes to a replay before the engine could refuse it.
    assert outcomes == [LiveUpdateOutcome.UPDATED] + [LiveUpdateOutcome.LATE] * (
        len(days) - 1
    )
    in_order = _doubles(oldest_first)
    assert {matches for _, matches in in_order} == {limit}

    replay_ratings(as_of=PLAYED_ON + timedelta(days=len(days)))

    assert _doubles(newest_first) == in_order
    assert _doubles(oldest_first) == in_order


def test_two_doubles_formats_share_one_repeat_limit() -> None:
    players = four_players()
    limit = load_config().self_reported_max_repeats
    formats = [RatingFormat.DOUBLES, RatingFormat.MIXED_DOUBLES] * limit
    for day, rating_format in enumerate(formats):
        _self_reported(players, day, rating_format)

    recompute_ratings(as_of=PLAYED_ON + timedelta(days=len(formats)))

    assert {matches for _, matches in _doubles(players)} == {limit}


def test_the_engine_dataset_holds_both(players: list[Player]) -> None:
    app = direct_sender()
    app.send(players, S1)
    app.send(players, S1)

    dataset = build_engine_dataset()

    assert dataset.counts.matches == 2
    assert len(dataset.matches) == 2
