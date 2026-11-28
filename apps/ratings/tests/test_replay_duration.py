"""How long a replay took, stored on its ``RatingReplay`` (#141).

``replay_ratings()`` and a writing ``recompute_ratings()`` measure the
wall time from just before the counted ledger is read to just after the
engine replay returns, and store it as ``duration``. A dry run stores
nothing. Made-up data only.
"""

from collections.abc import Iterator
from datetime import date, timedelta

import pytest

from apps.events.models import EventKind
from apps.events.tests.factories import EventFactory
from apps.matches.models import MatchFormat, Team
from apps.players.models import GenderDivision
from apps.ratings import services
from apps.ratings.models import RatingReplay, RatingReplayRequest, ReplayReason
from apps.ratings.services import recompute_ratings, replay_ratings
from apps.ratings.tests.builders import saved_match

pytestmark = pytest.mark.django_db

AS_OF = date(2026, 3, 31)
MENS_SINGLES = {Team.A: (GenderDivision.MENS,), Team.B: (GenderDivision.MENS,)}


@pytest.fixture(autouse=True)
def _one_counted_match() -> None:
    saved_match(
        match_format=MatchFormat.SINGLES,
        divisions=MENS_SINGLES,
        event=EventFactory.create(kind=EventKind.TOURNAMENT),
        played_on=date(2026, 3, 1),
    )


def _request() -> None:
    RatingReplayRequest.objects.create(
        earliest_date=date(2026, 3, 1), reason=ReplayReason.VOID
    )


def _fake_clock(monkeypatch: pytest.MonkeyPatch, *readings: float) -> None:
    values: Iterator[float] = iter(readings)
    monkeypatch.setattr(services.time, "monotonic", lambda: next(values))


def test_a_replay_stores_a_non_negative_duration() -> None:
    _request()

    replay_ratings(as_of=AS_OF)

    replay = RatingReplay.objects.get()
    assert replay.duration is not None
    assert replay.duration >= timedelta(0)


def test_a_replay_stores_the_time_from_the_ledger_read_to_the_engine_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _request()
    _fake_clock(monkeypatch, 100.0, 103.25)

    replay_ratings(as_of=AS_OF)

    assert RatingReplay.objects.get().duration == timedelta(seconds=3.25)


def test_a_writing_recompute_stores_its_duration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fake_clock(monkeypatch, 50.0, 50.5)

    recompute_ratings()

    assert RatingReplay.objects.get().duration == timedelta(seconds=0.5)


def test_a_dry_run_stores_no_replay() -> None:
    recompute_ratings(dry_run=True)

    assert not RatingReplay.objects.exists()


def test_record_replay_stores_no_duration_by_default() -> None:
    from apps.ratings.tests.factories import replay_provenance

    replay = services.record_replay(replay_provenance())

    assert replay.duration is None
