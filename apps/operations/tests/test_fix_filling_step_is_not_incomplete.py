"""The step still being filled is not marked incomplete on a healthy
system (#804, ADR 0165 OD24).

At 12:04 the hour of 12:00 holds 1 of its 12 samples because the others
are not due yet, not because any is missing. Made-up data only.
"""

from datetime import UTC, datetime, timedelta

import pytest

from apps.operations.models import Sample
from apps.operations.registry import Cadence
from apps.operations.services import Point, TimeRange, read_series
from apps.operations.tests.registering import make_metric, register

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("empty_registry")]

# Noon starts an hour, and a 4-hour step too.
START = datetime(2026, 12, 27, 12, tzinfo=UTC)
# The beat entry samples this long after each 5 minutes begin.
SAMPLED_AFTER = timedelta(minutes=3)


def _newest(
    time_range: TimeRange, now: datetime, monkeypatch: pytest.MonkeyPatch
) -> Point:
    monkeypatch.setattr("django.utils.timezone.now", lambda: now)
    [series] = read_series(["made_up"], time_range)["made_up"]
    return series.points[-1]


@pytest.mark.parametrize(
    ("time_range", "cadence", "minutes"),
    [
        (TimeRange.WEEK, Cadence.FIVE_MINUTES, 60),
        (TimeRange.MONTH, Cadence.FIVE_MINUTES, 240),
        (TimeRange.MONTH, Cadence.HOUR, 240),
    ],
)
def test_a_healthy_series_is_complete_at_every_minute(
    time_range: TimeRange,
    cadence: Cadence,
    minutes: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    register(make_metric(cadence=cadence))
    flagged = []
    shown = 0
    for minute in range(minutes):
        now = START + timedelta(minutes=minute)
        due = now - SAMPLED_AFTER
        if (due - START) % cadence.value == timedelta():
            Sample.objects.create(metric="made_up", at=due, value=1)
        point = _newest(time_range, now, monkeypatch)
        if point.at == START:
            shown += 1
            if point.incomplete:
                flagged.append(minute)

    assert flagged == []
    # From the first sample on, the step is shown.
    assert shown == minutes - 3


def test_a_filling_step_that_missed_most_samples_is_incomplete(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    register(make_metric())
    Sample.objects.create(metric="made_up", at=START, value=1)

    # At 12:34 the samples of 12:00 to 12:25 are due, and 1 of 6 is there.
    point = _newest(TimeRange.WEEK, START + timedelta(minutes=34), monkeypatch)

    assert (point.at, point.incomplete) == (START, True)
