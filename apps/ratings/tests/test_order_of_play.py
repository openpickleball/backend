"""The engine's order of play for backend matches (#789). Made-up data only."""

from datetime import UTC, date, datetime, timedelta

import open_engine
import pytest

from apps.events.models import Event
from apps.events.tests.factories import EventFactory
from apps.matches.models import Match
from apps.matches.tests.test_partner_api import PLAYED_ON, _scene
from apps.ratings.engine_adapter import in_order_of_play, to_engine_match
from apps.ratings.tests.builders import saved_match

pytestmark = pytest.mark.django_db

DAY = date(2026, 3, 1)


@pytest.fixture
def event() -> Event:
    made: Event = EventFactory.create()
    return made


def _match(
    event: Event, *, sequence: int = 0, day: date = DAY, hour: int = -1
) -> Match:
    """A match, played at ``hour`` UTC with a -5 h offset, or with no time."""
    if hour < 0:
        return saved_match(event=event, sequence=sequence, played_on=day)[0]
    return saved_match(
        event=event,
        sequence=sequence,
        played_on=day,
        played_at=datetime(day.year, day.month, day.day, hour, tzinfo=UTC),
        played_at_utc_offset=-300,
    )[0]


def test_a_day_plays_untimed_matches_by_sequence_then_timed_ones_by_time(
    event: Event,
) -> None:
    late = _match(event, hour=20)
    early = _match(event, hour=15, sequence=9)
    second = _match(event, sequence=2)
    first = _match(event, sequence=1)
    next_day = _match(event, day=DAY + timedelta(days=1))
    day_before = _match(event, day=DAY - timedelta(days=1), hour=20)

    ordered = in_order_of_play([next_day, late, early, second, first, day_before])

    assert ordered == [day_before, first, second, early, late, next_day]


def test_equal_places_are_ordered_by_code(event: Event) -> None:
    matches = [_match(event) for _ in range(6)]

    ordered = in_order_of_play(matches)

    codes = [match.public_code for match in ordered]
    assert codes == sorted(codes)
    assert len(codes) == 6


def test_it_is_the_engines_own_order(event: Event) -> None:
    matches = [
        _match(event, sequence=sequence, hour=hour)
        for sequence in (2, 0, 1)
        for hour in (-1, 18, 14)
    ]

    ordered = in_order_of_play(matches)

    assert [match.public_code for match in ordered] == [
        match.match_id
        for match in sorted(map(to_engine_match, matches), key=open_engine.ledger_order)
    ]


def test_a_partners_day_plays_the_matches_with_no_start_time_first() -> None:
    # Sent in another order than played. The untimed one is played before the
    # timed ones, whatever its real place in the day (#941, ADR 0179).
    scene = _scene()
    day = PLAYED_ON.isoformat()
    sent = {
        "evening": f"{day}T19:00-05:00",
        "no time": None,
        "morning": f"{day}T09:00-05:00",
        # The clock reads later than the morning match, but it started earlier.
        "another offset": f"{day}T12:00+02:00",
    }
    names = {}
    for loser, (name, played_at) in enumerate(sent.items()):
        response = scene.post(
            scene.payload(played_at=played_at, games=[{"team_a": 11, "team_b": loser}])
        )
        assert response.status_code == 201, response.content
        names[response.json()["code"]] = name

    ordered = in_order_of_play(Match.objects.filter(public_code__in=names))

    assert [names[match.public_code] for match in ordered] == [
        "no time",
        "another offset",
        "morning",
        "evening",
    ]
