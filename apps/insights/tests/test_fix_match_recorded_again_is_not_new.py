"""A match recorded again counted as a new one (#735, ADR 0164): twenty
corrections, or twenty matches voided and sent again, cancelled out, and one
really new match stood alone in the next release. Made-up data only."""

from datetime import date, timedelta
from typing import Any

import pytest

from apps.insights.community import prediction_charts, release_charts
from apps.insights.models import ReleaseCadence
from apps.insights.tests.community_data import (
    play_game,
    predicted_matches,
    record,
    store_update,
    stored,
)
from apps.matches.models import Match, MatchParticipant, MatchStatus, Team
from apps.matches.tests.factories import MatchFactory, raw_update
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory
from apps.ratings.models import RatingReplay
from apps.ratings.tests.factories import make_replay

pytestmark = pytest.mark.django_db

MONDAY = date(2026, 6, 29)
TUESDAY = MONDAY + timedelta(days=1)
NEXT_MONDAY = MONDAY + timedelta(days=7)
PREDICTIONS = ReleaseCadence.PREDICTIONS


@pytest.fixture
def replay() -> RatingReplay:
    return make_replay()


def _release(today: date) -> None:
    release_charts(PREDICTIONS, prediction_charts, today=today)


def _line_up(match: Match, players: list[Player]) -> None:
    for player, team in zip(players, Team, strict=True):
        MatchParticipant.objects.create(match=match, player=player, team=team)


@pytest.fixture
def twenty(replay: RatingReplay) -> list[tuple[Match, list[Player]]]:
    """Twenty singles matches of the last release, which has 200 matches."""
    predicted_matches(160, 0.45, replay, wins=60, team=Team.A)
    predicted_matches(20, 0.35, replay, wins=5, team=Team.A)
    lined_up = []
    for match in predicted_matches(20, 0.45, replay, team=Team.A, format="singles"):
        players = PlayerFactory.create_batch(2)
        _line_up(match, players)
        lined_up.append((match, players))
    _release(MONDAY)
    assert {chart["status"] for chart in stored(PREDICTIONS).charts} == {"published"}
    return lined_up


def _again(
    old: Match, players: list[Player], replay: RatingReplay, winner: Team, **values: Any
) -> None:
    raw_update(old, status=MatchStatus.VOIDED)
    match = MatchFactory.create(
        status=MatchStatus.CONFIRMED,
        format=old.format,
        played_on=old.played_on,
        participants=False,
        games=False,
        **values,
    )
    record(match, TUESDAY)
    _line_up(match, players)
    play_game(match, winner)
    store_update(match, 0.45, replay)


def _check_one_new_match_stays_hidden(replay: RatingReplay) -> None:
    before = stored(PREDICTIONS)
    [new] = predicted_matches(1, 0.35, replay, wins=1, recorded_on=TUESDAY)
    _line_up(new, PlayerFactory.create_batch(2))

    _release(NEXT_MONDAY)

    after = stored(PREDICTIONS)
    assert (after.released_on, after.charts) == (before.released_on, before.charts)


def test_twenty_corrections_do_not_let_one_new_match_stand_alone(
    replay: RatingReplay, twenty: list[tuple[Match, list[Player]]]
) -> None:
    """With other players too: a correction may change them."""
    for old, _ in twenty:
        _again(old, PlayerFactory.create_batch(2), replay, Team.B, corrects=old)

    _check_one_new_match_stays_hidden(replay)


@pytest.mark.parametrize("winner", [Team.B, Team.A])
@pytest.mark.parametrize("swapped", [False, True])
def test_twenty_matches_voided_and_sent_again_do_not_either(
    replay: RatingReplay,
    twenty: list[tuple[Match, list[Player]]],
    winner: Team,
    swapped: bool,
) -> None:
    """Nothing links the new row to the voided one. Team B won before."""
    for old, players in twenty:
        _again(old, players[::-1] if swapped else players, replay, winner)

    _check_one_new_match_stays_hidden(replay)
