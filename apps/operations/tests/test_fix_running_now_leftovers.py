"""An entry whose end could not be written is no run (#807, ADR 0165).
Made-up data only."""

from datetime import UTC, datetime, timedelta

import pytest

from apps.accounts.tests.factories import UserFactory
from apps.operations import task_health
from apps.operations.dashboard import View
from apps.operations.services import TimeRange
from config import operations, task_counters
from config.tests.counter_store import CounterStore

pytestmark = pytest.mark.django_db

NOW = datetime(2026, 3, 9, 12, 2, 30, tzinfo=UTC)
PING = "config.ping"


@pytest.mark.parametrize(
    ("last_sign", "states"),
    [
        # The worker lives, long after the hard time limit of the run.
        (timedelta(seconds=20), []),
        # It was killed, but it had lived past that limit too.
        (timedelta(minutes=10), []),
        # It was killed during the run.
        (timedelta(minutes=59), ["Never finished"]),
    ],
)
def test_running_now_leaves_out_an_entry_that_was_left_behind(
    monkeypatch: pytest.MonkeyPatch,
    counter_store: CounterStore,
    last_sign: timedelta,
    states: list[str],
) -> None:
    monkeypatch.setattr("django.utils.timezone.now", lambda: NOW)
    monkeypatch.setattr(operations, "_read_heartbeat", lambda: NOW)
    started = int((NOW - timedelta(hours=1)).timestamp() * 1000)
    counter_store.hashes[task_counters.RUNNING] = {"made-up:0": f"{PING}|{started}"}
    counter_store.hashes[task_counters.WORKERS] = {
        "made-up": str(int((NOW - last_sign).timestamp()))
    }

    view = View(UserFactory.create(is_staff=True), TimeRange.DAY)

    rows = task_health.running_now(view)["rows"]
    assert [row.state for row in rows] == states
