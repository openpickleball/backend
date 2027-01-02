"""Every rating stored from now on is in the units of parameter set v2 (#881).

A replay and a live update both store the set and its fingerprint, and a new
player starts at 3.0. Real matches and the real engine, made-up data only.
"""

import pytest

from apps.events.models import EventKind
from apps.events.tests.factories import EventFactory
from apps.matches.models import Match, MatchFormat, Team
from apps.players.tests.factories import PlayerFactory
from apps.ratings.models import RatingHistory, RatingReplay, RatingState
from apps.ratings.services import (
    LiveUpdateOutcome,
    recompute_ratings,
    update_ratings_for_match,
)
from apps.ratings.tests.builders import saved_match

pytestmark = pytest.mark.django_db

SET = ("v2", "90cd033631e6dc04")


def _first_match() -> Match:
    """A singles match between two players with no rating."""
    match, _ = saved_match(
        match_format=MatchFormat.SINGLES,
        players={Team.A: [PlayerFactory.create()], Team.B: [PlayerFactory.create()]},
        event=EventFactory.create(kind=EventKind.TOURNAMENT),
    )
    return match


def _sets(
    model: type[RatingState] | type[RatingHistory],
) -> set[tuple[str | None, str]]:
    return {
        (row.params_version, row.parameter_fingerprint) for row in model.objects.all()
    }


def test_a_live_update_stores_the_set_and_starts_from_3() -> None:
    match = _first_match()

    assert update_ratings_for_match(match.pk) == LiveUpdateOutcome.UPDATED

    assert _sets(RatingState) == _sets(RatingHistory) == {SET}
    rows = RatingHistory.objects.all()
    assert len(rows) == 2
    for row in rows:
        assert row.delta is not None
        assert row.rating - row.delta == pytest.approx(3.0, abs=0.001)


def test_a_replay_stores_the_set() -> None:
    _first_match()

    recompute_ratings()

    assert _sets(RatingState) == _sets(RatingHistory) == {SET}
    replay = RatingReplay.objects.get()
    assert (replay.params_version, replay.parameter_fingerprint) == SET
