"""An hour that is only partly known is a gap, and no gap is left out in the
middle of a chart (#807, ADR 0165: OD21, OD22, OD23). Made-up data only."""

from datetime import UTC, datetime, timedelta

import pytest

from apps.accounts.tests.factories import UserFactory
from apps.operations import collectors, task_health
from apps.operations.dashboard import HistoryChart, View
from apps.operations.models import Sample
from apps.operations.registry import Cadence, Combine, Reading
from apps.operations.services import TimeRange, read_series, take_samples
from apps.operations.tests.registering import make_metric, register
from config import counters, operations
from config.tests.counter_store import CounterStore

pytestmark = pytest.mark.django_db

NOW = datetime(2026, 12, 27, 12, 33, tzinfo=UTC)
NOON = datetime(2026, 12, 27, 12, tzinfo=UTC)
MINUTE = timedelta(minutes=1)
HOUR = timedelta(hours=1)
PING = "config.ping"


@pytest.mark.parametrize(
    ("now", "oldest"),
    [
        # 06:00 to 06:33 is no longer in the counters.
        (NOW, NOON - 5 * HOUR),
        (NOON + 3 * MINUTE, NOON - 5 * HOUR),
        # Every part of 06:00 to 07:00 is still there.
        (NOON, NOON - 6 * HOUR),
    ],
)
@pytest.mark.usefixtures("empty_registry")
def test_od22_only_steps_that_the_counters_still_hold_are_stored(
    now: datetime, oldest: datetime
) -> None:
    asked: list[datetime] = []

    def read(at: datetime) -> list[Reading]:
        asked.append(at)
        return [Reading("made_up", 1)]

    register(
        make_metric(cadence=Cadence.HOUR, combine=Combine.TOTAL, finished=True),
        read=read,
    )

    take_samples(now)

    assert asked[0] == oldest
    assert asked[-1] == NOON - HOUR


def test_od23_the_page_adds_no_part_of_an_hour_that_is_a_gap(
    monkeypatch: pytest.MonkeyPatch, counter_store: CounterStore
) -> None:
    monkeypatch.setattr("django.utils.timezone.now", lambda: NOW)
    monkeypatch.setattr(operations, "_read_heartbeat", lambda: NOW)
    for at, count in ((NOON - 6 * HOUR + 35 * MINUTE, 100), (NOON - 5 * HOUR, 1)):
        key = counters.window_key("worker", at.timestamp())
        counter_store.hashes[key] = {f"started:{PING}": str(count)}

    view = View(UserFactory.create(is_staff=True), TimeRange.DAY)

    [row] = task_health.task_runs(view)["rows"]
    assert row.counts[0] == "1"


def test_od21_a_gap_before_a_newer_number_is_shown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The worker was away from 09:00 to 10:00, and came back. At 10:09 the
    hour that ended last could still come, but a newer one is there."""
    now = NOON - HOUR - 51 * MINUTE
    monkeypatch.setattr("django.utils.timezone.now", lambda: now)
    metric = collectors.WORKER_BUSY
    first = NOON - 4 * HOUR
    for n in range(12):
        Sample.objects.create(metric=metric.name, at=first + n * 5 * MINUTE, value=5)
    Sample.objects.create(metric=metric.name, at=first + 2 * HOUR, value=5)

    [series] = read_series([metric.name], TimeRange.WEEK)[metric.name]

    assert [(point.at, point.value) for point in series.points[-3:]] == [
        (first, 5),
        (first + HOUR, None),
        (first + 2 * HOUR, 5),
    ]
    chart = HistoryChart("busy", "Made up", metric.name, "Busy", series_label="Worker")
    chart.draw([series])
