"""What the first collectors read (#804). Made-up data only."""

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from django.conf import settings
from django.core.cache import cache
from django.utils import timezone

from apps.emails.models import QueuedEmail
from apps.operations import registry
from apps.operations.registry import Reading
from config import counters, operations, task_counters
from config.celery import HEARTBEAT_CACHE_KEY
from config.tests.counter_store import CounterStore

NOW = timezone.now()


def _read(name: str, now: datetime = NOW) -> list[Reading]:
    [collector] = [
        c for c in registry.collectors() if name in {m.name for m in c.metrics}
    ]
    return list(collector.read(now))


def _email(age: timedelta) -> None:
    email = QueuedEmail.objects.create(
        subject="Made up", body="Made up", to="made-up@example.com"
    )
    QueuedEmail.objects.filter(pk=email.pk).update(created_at=NOW - age)


def test_queue_lengths_have_one_reading_for_each_queue(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sizes = {queue.name: n for n, queue in enumerate(settings.CELERY_TASK_QUEUES)}
    monkeypatch.setattr(operations, "broker_queue_sizes", lambda: sizes)

    assert _read("queue_length") == [
        Reading("queue_length", n, name) for name, n in sizes.items()
    ]


@pytest.mark.django_db
def test_waiting_emails_are_counted_with_the_oldest_age() -> None:
    _email(timedelta(seconds=30))
    _email(timedelta(seconds=90))

    assert _read("emails_waiting") == [
        Reading("emails_waiting", 2),
        Reading("oldest_email_age", 90),
    ]


@pytest.mark.django_db
def test_an_empty_outbox_is_zero_and_not_a_gap() -> None:
    assert _read("emails_waiting") == [
        Reading("emails_waiting", 0),
        Reading("oldest_email_age", 0),
    ]


@pytest.mark.django_db
def test_an_email_queued_during_the_run_has_no_negative_age() -> None:
    _email(timedelta(seconds=-5))
    assert Reading("oldest_email_age", 0) in _read("oldest_email_age")


@pytest.mark.parametrize(("age", "expected"), [(120, 120), (-5, 0)])
def test_the_heartbeat_age(age: int, expected: int) -> None:
    cache.set(HEARTBEAT_CACHE_KEY, NOW - timedelta(seconds=age))
    assert _read("worker_heartbeat_age") == [Reading("worker_heartbeat_age", expected)]


def test_od21_no_stored_heartbeat_is_a_gap() -> None:
    cache.delete(HEARTBEAT_CACHE_KEY)
    assert _read("worker_heartbeat_age") == []


def test_no_transaction_is_open_while_another_service_answers() -> None:
    database: dict[str, Any] = {
        metric.name: collector.database
        for collector in registry.collectors()
        for metric in collector.metrics
    }
    assert database["queue_length"] is False
    assert database["worker_heartbeat_age"] is False
    assert database["emails_waiting"] is True
    assert database["worker_busy"] is False
    assert database["tasks_ended"] is False


# The task counters (#807)

HOUR = datetime(2026, 3, 9, 11, tzinfo=UTC)
PING = "config.ping"
REPLAY = "apps.ratings.tasks.replay_ratings"


def _window(store: CounterStore, minutes: int, **counts: int) -> None:
    at = (HOUR + timedelta(minutes=minutes)).timestamp()
    store.hashes[counters.window_key("worker", at)] = {
        name.replace("__", ":"): str(count) for name, count in counts.items()
    }


def test_how_busy_the_worker_was_in_five_minutes(counter_store: CounterStore) -> None:
    _window(counter_store, 5, ticks=150, busy=30)

    assert _read("worker_busy", HOUR + timedelta(minutes=5)) == [
        Reading("worker_busy", 20)
    ]


@pytest.mark.parametrize("counts", [{}, {"started:config.ping": 1}])
def test_od23_a_window_without_a_mark_is_a_gap(
    counter_store: CounterStore, counts: dict[str, int]
) -> None:
    _window(counter_store, 5, **counts)

    assert _read("worker_busy", HOUR + timedelta(minutes=5)) == []


def _values(readings: list[Reading], metric: str) -> dict[str, float]:
    return {r.label: r.value for r in readings if r.metric == metric and r.value}


def test_od23_an_hour_adds_up_the_windows_it_has(counter_store: CounterStore) -> None:
    _window(
        counter_store,
        0,
        ticks=1,
        busy=1,
        **{
            f"started:{PING}": 3,
            f"succeeded:{PING}": 2,
            f"failed:{PING}": 1,
            f"ms:{PING}": 1500,
        },
    )
    _window(
        counter_store,
        55,
        **{
            f"started:{REPLAY}": 1,
            f"retried:{REPLAY}": 1,
            f"unfinished:{REPLAY}": 2,
            f"succeeded:{PING}": 1,
            f"ms:{PING}": 500,
        },
    )
    # The next hour.
    _window(counter_store, 60, **{f"started:{PING}": 100})

    readings = _read("tasks_ended", HOUR)

    assert [(r.label, r.value) for r in readings if r.metric == "tasks_ended"] == [
        ("succeeded", 3),
        ("failed", 1),
        ("retried", 1),
        ("unfinished", 2),
    ]
    assert _values(readings, "task_starts") == {PING: 3, REPLAY: 1}
    assert _values(readings, "task_successes") == {PING: 3}
    assert _values(readings, "task_failures") == {PING: 1}
    assert _values(readings, "task_retries") == {REPLAY: 1}
    assert _values(readings, "task_unfinished") == {REPLAY: 2}
    assert _values(readings, "task_seconds") == {PING: 2}


def test_od21_a_quiet_hour_is_zero_and_an_hour_without_a_key_is_a_gap(
    counter_store: CounterStore,
) -> None:
    assert _read("tasks_ended", HOUR) == []

    _window(counter_store, 30, ticks=150, busy=0)

    ended = [r for r in _read("tasks_ended", HOUR) if r.metric == "tasks_ended"]
    assert [r.value for r in ended] == [0, 0, 0, 0]


def test_od2_a_name_in_valkey_that_is_not_listed_is_not_read(
    counter_store: CounterStore,
) -> None:
    _window(counter_store, 0, **{"started:made.up": 5, "made up": 1})

    readings = _read("tasks_ended", HOUR)

    assert {r.label for r in readings if r.metric == "task_starts"} == set(
        task_counters.LABELS
    )
    assert _values(readings, "task_starts") == {}
