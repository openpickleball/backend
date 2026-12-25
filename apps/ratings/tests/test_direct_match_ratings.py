"""A confirmed direct match rates like any counted match (#555, ADR 0128).

An application with direct authority records a match with no Event and
its own match type label. The match is pending until one player on each
team confirms it. Once confirmed, the adapter passes the stored label as
the engine match type and the confirming players as ``confirmed_by``. A
live update writes rating history for it, and a full replay counts it.
Each step goes through the real services. Made-up data only.
"""

from datetime import date

import open_engine
import pytest

from apps.matches.models import (
    DirectMatchType,
    Match,
    MatchFormat,
    MatchStatus,
    RatingFormat,
)
from apps.matches.services import record_match
from apps.matches.tests.factories import direct_application
from apps.matches.workflow import confirm_match
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory
from apps.ratings.engine_adapter import counted_engine_matches, to_engine_match
from apps.ratings.models import RatingChangeKind, RatingHistory, RatingState
from apps.ratings.services import (
    LiveUpdateOutcome,
    recompute_ratings,
    update_ratings_for_match,
)

pytestmark = pytest.mark.django_db

PLAYED_ON = date(2026, 3, 1)
GAMES = [(11, 4), (11, 6)]

ENGINE_TYPES = {
    DirectMatchType.TOURNAMENT: open_engine.MatchType.TOURNAMENT,
    DirectMatchType.LEAGUE: open_engine.MatchType.LEAGUE,
    DirectMatchType.REC_VERIFIED: open_engine.MatchType.REC_VERIFIED,
}


def _confirmed_direct_match(
    match_type: DirectMatchType,
) -> tuple[Match, list[Player], list[Player]]:
    """A direct doubles match, confirmed by one player on each team.

    The returned teams hold the confirming player first.
    """
    players = [PlayerFactory.create() for _ in range(4)]
    team_a, team_b = players[:2], players[2:]
    match = record_match(
        format=MatchFormat.DOUBLES,
        team_a=team_a,
        team_b=team_b,
        games=GAMES,
        played_on=PLAYED_ON,
        submitted_by_application=direct_application(),
        match_type=match_type,
    ).match
    assert match.event_id is None
    assert match.status == MatchStatus.PENDING
    assert update_ratings_for_match(match.pk) == LiveUpdateOutcome.NOT_COUNTED

    confirm_match(match, actor=team_a[0].account)
    confirm_match(match, actor=team_b[0].account)
    match.refresh_from_db()
    assert match.status == MatchStatus.CONFIRMED
    return match, team_a, team_b


@pytest.mark.parametrize("match_type", list(DirectMatchType))
def test_the_engine_gets_the_stored_label_and_the_confirmers(
    match_type: DirectMatchType,
) -> None:
    match, team_a, team_b = _confirmed_direct_match(match_type)

    engine_match = to_engine_match(Match.objects.get(pk=match.pk))

    assert match.match_type == match_type
    assert engine_match.match_type is ENGINE_TYPES[match_type]
    assert engine_match.confirmed_by == frozenset(
        {str(team_a[0].public_code), str(team_b[0].public_code)}
    )
    assert [m.match_id for m in counted_engine_matches()] == [match.public_code]


def test_a_live_update_writes_rating_history_for_a_direct_match() -> None:
    match, team_a, team_b = _confirmed_direct_match(DirectMatchType.LEAGUE)
    players = [*team_a, *team_b]

    assert update_ratings_for_match(match.pk) == LiveUpdateOutcome.UPDATED

    history = RatingHistory.objects.filter(
        match=match, kind=RatingChangeKind.LIVE_UPDATE
    )
    assert {row.player_id for row in history} == {p.pk for p in players}
    assert {row.rating_format for row in history} >= {RatingFormat.DOUBLES}
    states = {
        state.player_id: state
        for state in RatingState.objects.filter(rating_format=RatingFormat.DOUBLES)
    }
    # Team A won: both its players rate above both of team B's.
    assert min(states[p.pk].rating for p in team_a) > max(
        states[p.pk].rating for p in team_b
    )


def test_a_replay_counts_a_direct_match() -> None:
    match, team_a, team_b = _confirmed_direct_match(DirectMatchType.TOURNAMENT)

    result = recompute_ratings(as_of=PLAYED_ON)

    assert [m.match_id for m in counted_engine_matches()] == [match.public_code]
    assert result.matches_counted == 1
    replayed = RatingHistory.objects.filter(kind=RatingChangeKind.REPLAY)
    assert {row.player_id for row in replayed} == {p.pk for p in [*team_a, *team_b]}
    state = RatingState.objects.get(
        player=team_a[0], rating_format=RatingFormat.DOUBLES
    )
    assert state.matches_played == 1
