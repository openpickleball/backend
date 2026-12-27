"""Defects found in the review of the scheduled job alert (#142, ADR 0169).

Made-up data only. The ordinary tests are in ``test_scheduled_jobs.py``.
"""

import logging
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
import sentry_sdk
from celery import shared_task
from celery.schedules import crontab
from django.core.cache import cache

from config import scheduled_jobs
from config.scheduled_jobs import (
    LAST_CHECK_CACHE_KEY,
    RESUMED_CACHE_KEY,
    check_jobs,
    record_failure,
    record_success,
)

LOGGER = "config.scheduled_jobs"
NOW = datetime(2026, 12, 21, 12, 11, tzinfo=UTC)
MINUTE = timedelta(minutes=1)
DAY = timedelta(days=1)
JOB = "made-up-reviewed-job"
TASK = "config.tests.made_up_reviewed_job"


@shared_task(name=TASK, soft_time_limit=240, time_limit=300)
def made_up_reviewed_job() -> None:
    """Never run. The check reads its time limit."""


@pytest.fixture(autouse=True)
def empty_cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


@pytest.fixture(autouse=True)
def job(settings: Any) -> dict[str, Any]:
    """One made-up daily job in place of the real schedule."""
    entry: dict[str, Any] = {
        "task": TASK,
        "schedule": crontab(hour=3, minute=0),
        "options": {"expire_seconds": 3600},
    }
    settings.CELERY_BEAT_SCHEDULE = {JOB: entry}
    return entry


@pytest.fixture
def every_minute(job: dict[str, Any]) -> None:
    job["schedule"] = crontab()
    job["options"] = {"expire_seconds": 55}


@pytest.fixture
def alerts() -> Iterator[list[tuple[str, list[str] | None]]]:
    """Each error's text, with the fingerprint Sentry would read."""
    seen: list[tuple[str, list[str] | None]] = []

    class Spy(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            fingerprint = sentry_sdk.get_current_scope()._fingerprint
            seen.append((record.getMessage(), fingerprint))

    handler = Spy(level=logging.ERROR)
    log = logging.getLogger(LOGGER)
    log.addHandler(handler)
    yield seen
    log.removeHandler(handler)


def _check(now: datetime, *, gap: timedelta = 15 * MINUTE) -> None:
    cache.set(LAST_CHECK_CACHE_KEY, now - gap, None)
    check_jobs(now)


def test_a_job_broken_for_forty_days_stays_one_incident(
    alerts: list[tuple[str, list[str] | None]], monkeypatch: pytest.MonkeyPatch
) -> None:
    # The cache drops what is not renewed for 30 days. LocMemCache reads
    # the time from time.time().
    clock = [NOW.timestamp()]
    monkeypatch.setattr(time, "time", lambda: clock[0])
    record_success(JOB, NOW)
    record_failure(JOB)

    for day in range(2, 41):
        now = NOW + day * DAY + day * MINUTE
        clock[0] = now.timestamp()
        _check(now)

    assert len(alerts) == 39
    assert {tuple(fingerprint or ()) for _, fingerprint in alerts} == {
        ("scheduled-job-late", JOB, NOW.isoformat())
    }
    assert {message for message, _ in alerts} == {
        f"The scheduled job {JOB} is failing: no run has succeeded since "
        "2026-12-21 12:11 UTC, and 1 failed since."
    }


def test_a_failed_read_of_the_count_does_not_lose_the_alert(
    alerts: list[tuple[str, list[str] | None]], monkeypatch: pytest.MonkeyPatch
) -> None:
    record_success(JOB, NOW - 3 * DAY)
    real_get = cache.get

    def get(key: str, *args: Any) -> Any:
        if key == scheduled_jobs.failures_key(JOB):
            raise ConnectionError
        return real_get(key, *args)

    with monkeypatch.context() as patch:
        patch.setattr(cache, "get", get)
        _check(NOW)
    [(unchecked, _)] = alerts
    assert "could not be checked" in unchecked

    _check(NOW + 15 * MINUTE)

    assert len(alerts) == 2
    assert alerts[1][0].startswith(f"The scheduled job {JOB} is late: ")


@pytest.mark.usefixtures("every_minute")
def test_one_long_replay_between_two_checks_is_not_a_pause(
    alerts: list[tuple[str, list[str] | None]],
) -> None:
    # 15 minutes between checks, and a replay of up to 30 that holds the
    # worker. A job that was already late must still be reported.
    record_success(JOB, NOW - DAY)

    _check(NOW, gap=46 * MINUTE)

    assert len(alerts) == 1
    assert cache.get(RESUMED_CACHE_KEY) is None


@pytest.mark.usefixtures("every_minute")
def test_the_longest_gap_that_is_no_pause_makes_no_job_late(
    alerts: list[tuple[str, list[str] | None]],
) -> None:
    record_success(JOB, NOW - 55 * MINUTE)

    _check(NOW, gap=55 * MINUTE)

    assert alerts == []
    assert cache.get(RESUMED_CACHE_KEY) is None


def test_a_worker_clock_behind_beats_does_not_make_a_run_due_again(
    alerts: list[tuple[str, list[str] | None]],
) -> None:
    # Beat sent it at 03:00. On the worker's clock it ended just before.
    record_success(JOB, datetime(2026, 12, 21, 2, 59, 59, 900000, tzinfo=UTC))

    _check(datetime(2026, 12, 21, 12, 11, tzinfo=UTC))
    _check(datetime(2026, 12, 22, 4, 5, tzinfo=UTC))
    assert alerts == []

    _check(datetime(2026, 12, 22, 4, 6, tzinfo=UTC))
    assert len(alerts) == 1
