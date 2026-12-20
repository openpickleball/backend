"""Two matches with the same teams, date, and scores both change ratings
(#712, ADR 0148). Made-up data only."""

from datetime import timedelta

import pytest

from apps.matches.models import Match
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
from apps.ratings.services import LiveUpdateOutcome, update_ratings_for_match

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


def test_the_engine_dataset_holds_both(players: list[Player]) -> None:
    app = direct_sender()
    app.send(players, S1)
    app.send(players, S1)

    dataset = build_engine_dataset()

    assert dataset.counts.matches == 2
    assert len(dataset.matches) == 2
