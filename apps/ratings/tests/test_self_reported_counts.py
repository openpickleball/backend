"""Confirmed self-reported matches count; pending ones do not (issue #418).

openpickleball/.github#14, as amended, says confirmed self-reported
matches count toward ratings at their lower weight and cannot make a
rating established on their own. The engine labels a rating established,
and shows a reliability of 60 or more, only with enough verified
(tournament, league, or rec verified) matches (ADR 0161). Each case goes
through the real services: a player's own submission, the other team's
confirmation, the live update, and a full replay. Made-up data only.
"""

from collections.abc import Callable
from contextlib import AbstractContextManager
from datetime import date, timedelta

import pytest

from apps.matches.models import (
    Match,
    MatchFormat,
    MatchStatus,
    MatchType,
    RatingFormat,
)
from apps.matches.services import record_match
from apps.matches.workflow import confirm_match
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory
from apps.ratings.engine_adapter import counted_engine_matches, load_config
from apps.ratings.models import RatingState
from apps.ratings.services import (
    LiveUpdateOutcome,
    recompute_ratings,
    update_ratings_for_match,
)

pytestmark = pytest.mark.django_db

PLAYED_ON = date(2026, 3, 1)
GAMES = [(11, 4), (11, 6)]

CaptureCallbacks = Callable[..., AbstractContextManager[object]]


def _players(count: int) -> list[Player]:
    return [PlayerFactory.create() for _ in range(count)]


def _submit(
    team_a: list[Player], team_b: list[Player], *, played_on: date = PLAYED_ON
) -> Match:
    """A self-reported match, submitted by team A's first player.

    As the match submission operation does, the submission is the
    submitter's own confirmation, so the match waits for team B's.
    """
    match = record_match(
        format=MatchFormat.DOUBLES if len(team_a) == 2 else MatchFormat.SINGLES,
        team_a=team_a,
        team_b=team_b,
        games=GAMES,
        played_on=played_on,
        submitted_by_user=team_a[0].account,
    ).match
    assert match.match_type == MatchType.SELF_REPORTED
    return confirm_match(match, actor=team_a[0].account)


def _in_ledger(match: Match) -> list[str]:
    """The match's code, once for each time the counted ledger holds it."""
    return [
        m.match_id for m in counted_engine_matches() if m.match_id == match.public_code
    ]


def test_a_confirmed_self_reported_match_counts_and_moves_both_teams(
    django_capture_on_commit_callbacks: CaptureCallbacks,
) -> None:
    players = _players(4)
    team_a, team_b = players[:2], players[2:]
    match = _submit(team_a, team_b)

    with django_capture_on_commit_callbacks(execute=True):
        confirm_match(match, actor=team_b[0].account)

    match.refresh_from_db()
    assert match.status == MatchStatus.CONFIRMED
    assert _in_ledger(match) == [match.public_code]
    states = {
        state.player_id: state
        for state in RatingState.objects.filter(rating_format=RatingFormat.DOUBLES)
    }
    assert set(states) == {player.pk for player in players}
    # Team A won: both its players rate above both of team B's.
    assert min(states[p.pk].rating for p in team_a) > max(
        states[p.pk].rating for p in team_b
    )


def test_a_pending_self_reported_match_does_not_count(
    django_capture_on_commit_callbacks: CaptureCallbacks,
) -> None:
    players = _players(4)
    with django_capture_on_commit_callbacks(execute=True):
        match = _submit(players[:2], players[2:])

    assert match.status == MatchStatus.PENDING
    assert _in_ledger(match) == []
    assert update_ratings_for_match(match.pk) == LiveUpdateOutcome.NOT_COUNTED
    assert not RatingState.objects.exists()


def test_the_engine_rule_the_api_describes() -> None:
    """The API's descriptions say 60 and 3 (``apps/ratings/schemas.py``)."""
    config = load_config()

    assert config.established_reliability_threshold == 60
    assert config.established_min_verified_matches == 3


def test_only_self_reported_matches_stay_below_the_established_threshold(
    django_capture_on_commit_callbacks: CaptureCallbacks,
) -> None:
    """Many confirmed wins against different opponents, none verified.

    Without the engine's rule, this player's reliability would pass the
    threshold (openpickleball/engine#164). It holds after the live
    updates and after the recompute.
    """
    player = PlayerFactory.create()
    opponents = _players(30)
    for days, opponent in enumerate(opponents):
        match = _submit(
            [player], [opponent], played_on=PLAYED_ON + timedelta(days=days)
        )
        with django_capture_on_commit_callbacks(execute=True):
            confirm_match(match, actor=opponent.account)

    threshold = load_config().established_reliability_threshold
    live = RatingState.objects.get(player=player, rating_format=RatingFormat.SINGLES)
    assert live.provisional is True
    assert live.matches_played == len(opponents)
    assert live.reliability < threshold
    assert live.established is False

    # A fixed date, so reliability does not decay as the test ages.
    recompute_ratings(as_of=PLAYED_ON + timedelta(days=len(opponents)))

    state = RatingState.objects.get(player=player, rating_format=RatingFormat.SINGLES)
    assert state.provisional is False
    assert state.matches_played == len(opponents)
    assert state.reliability < threshold
    assert state.established is False
    assert not RatingState.objects.filter(established=True).exists()
