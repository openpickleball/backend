"""A live update that the snapshot cannot continue asks for its replay with
the reason ``replay_needed``, and only a late match with ``late`` (#812).

``RatingReplay.reasons`` keeps the reason and staff see it in a chart, so a
new config or a correction must not count as a late match. Made-up data only.
"""

from collections.abc import Callable
from datetime import timedelta

import pytest

from apps.events.models import EventKind
from apps.events.tests.factories import EventFactory
from apps.matches.models import Match, MatchFormat, Team
from apps.matches.tests.factories import raw_update
from apps.players.models import GenderDivision, Player
from apps.ratings.models import EngineSnapshot, RatingReplayRequest, RatingState
from apps.ratings.services import update_ratings_for_match
from apps.ratings.tests.builders import PLAYED_ON, saved_match

pytestmark = pytest.mark.django_db

MENS_SINGLES = {Team.A: (GenderDivision.MENS,), Team.B: (GenderDivision.MENS,)}


def _singles(
    players: dict[Team, list[Player]] | None = None, days: int = 0
) -> tuple[Match, dict[Team, list[Player]]]:
    return saved_match(
        match_format=MatchFormat.SINGLES,
        divisions=MENS_SINGLES,
        players=players,
        event=EventFactory.create(kind=EventKind.TOURNAMENT),
        played_on=PLAYED_ON + timedelta(days=days),
    )


def _refused_by_a_replay(first: Match, second: Match) -> None:
    row = EngineSnapshot.objects.get()
    row.snapshot["reserved_match_ids"] = [str(second.public_code)]
    row.save()


def _dropped_by_a_replay(first: Match, second: Match) -> None:
    before = EngineSnapshot.objects.get().snapshot
    assert update_ratings_for_match(second.pk) == "updated"
    row = EngineSnapshot.objects.get()
    row.snapshot = before
    row.save()


def _corrects_a_rated_match(first: Match, second: Match) -> None:
    raw_update(second, corrects=first)


def _another_config(first: Match, second: Match) -> None:
    row = EngineSnapshot.objects.get()
    row.config_version = "0.0.1"
    row.save()


def _another_parameter_set(first: Match, second: Match) -> None:
    for state in RatingState.objects.all():
        state.parameter_fingerprint = "made-up-older-fingerprint"
        state.save()


@pytest.mark.parametrize(
    "change",
    [
        _refused_by_a_replay,
        _dropped_by_a_replay,
        _corrects_a_rated_match,
        _another_config,
        _another_parameter_set,
    ],
)
def test_what_the_snapshot_cannot_continue_is_stored_as_replay_needed(
    change: Callable[[Match, Match], None],
) -> None:
    first, players = _singles()
    second, _ = _singles(players, days=1)
    assert update_ratings_for_match(first.pk) == "updated"
    change(first, second)

    assert update_ratings_for_match(second.pk) == "replay_needed"

    [request] = RatingReplayRequest.objects.all()
    assert request.reason == "replay_needed"


def test_a_late_match_is_still_stored_as_late() -> None:
    first, players = _singles(days=1)
    earlier, _ = _singles(players)
    assert update_ratings_for_match(first.pk) == "updated"

    assert update_ratings_for_match(earlier.pk) == "late"

    [request] = RatingReplayRequest.objects.all()
    assert request.reason == "late"
