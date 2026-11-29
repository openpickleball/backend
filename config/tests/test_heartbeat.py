"""The worker heartbeat (#66, ADR 0076).

Beat sends ``config.heartbeat`` every 5 minutes on the ``default`` queue.
The task stores the current UTC time in the cache under one fixed key, so
the staff Operations page can show when a worker last ran a task. It
takes no arguments and returns nothing, so running it twice is safe.
"""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from celery.schedules import crontab
from django.conf import settings
from django.core.cache import cache

from config import celery_app
from config.celery import HEARTBEAT_CACHE_KEY, HEARTBEAT_CACHE_SECONDS, heartbeat


@pytest.fixture(autouse=True)
def no_heartbeat() -> Iterator[None]:
    cache.delete(HEARTBEAT_CACHE_KEY)
    yield
    cache.delete(HEARTBEAT_CACHE_KEY)


def test_the_task_has_its_explicit_name_and_the_default_queue() -> None:
    assert heartbeat.name == "config.heartbeat"
    assert celery_app.tasks["config.heartbeat"] == heartbeat
    route = celery_app.amqp.router.route({}, "config.heartbeat")
    assert route["queue"].name == "default"


def test_the_task_stores_the_current_utc_time() -> None:
    before = datetime.now(UTC)

    result = heartbeat.delay().get()

    stored = cache.get(HEARTBEAT_CACHE_KEY)
    assert result is None
    assert isinstance(stored, datetime)
    assert stored.utcoffset() == timedelta(0)
    assert before <= stored <= datetime.now(UTC)


def test_running_it_twice_keeps_the_latest_time() -> None:
    heartbeat.delay().get()
    first = cache.get(HEARTBEAT_CACHE_KEY)

    heartbeat.delay().get()

    assert cache.get(HEARTBEAT_CACHE_KEY) >= first


def test_the_time_is_kept_for_seven_days(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict[str, Any]] = []

    class Spy:
        def set(self, key: str, value: Any, timeout: Any = None) -> None:
            calls.append({"key": key, "timeout": timeout})

    monkeypatch.setattr("config.celery.cache", Spy())

    heartbeat.delay().get()

    assert HEARTBEAT_CACHE_SECONDS == 7 * 24 * 60 * 60
    assert calls == [{"key": HEARTBEAT_CACHE_KEY, "timeout": HEARTBEAT_CACHE_SECONDS}]


def test_beat_sends_it_every_five_minutes() -> None:
    entry = settings.CELERY_BEAT_SCHEDULE["worker-heartbeat"]

    assert entry["task"] == "config.heartbeat"
    assert entry["schedule"] == crontab(minute="*/5")
    # A missed run is dropped, not queued behind the next one.
    assert entry["options"] == {"expire_seconds": 300}
    assert "args" not in entry
    assert "kwargs" not in entry
