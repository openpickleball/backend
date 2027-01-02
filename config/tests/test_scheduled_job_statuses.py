"""The Operations page and the alert judge a scheduled job by one set of
rules (#807, ADR 0169). Made-up data only."""

import logging
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from celery import shared_task
from celery.schedules import crontab
from django.conf import settings as django_settings
from django.core.cache import cache

from config import scheduled_jobs
from config.scheduled_jobs import (
    LAST_CHECK_CACHE_KEY,
    RESUMED_CACHE_KEY,
    JobState,
    JobStatus,
    check_jobs,
    failures_key,
    job_statuses,
    since_key,
)
from config.tests.test_settings import LOCAL_DEBUG, _run

NOW = datetime(2026, 12, 21, 12, 11, tzinfo=UTC)
MINUTE = timedelta(minutes=1)
JOB = "made-up-judged-job"
TASK = "config.tests.made_up_judged_job"


@shared_task(name=TASK, soft_time_limit=240, time_limit=300)
def made_up_judged_job() -> None:
    """Never run. The rules read its time limit."""


@pytest.fixture(autouse=True)
def job(settings: Any) -> Iterator[None]:
    settings.CELERY_BEAT_SCHEDULE = {
        JOB: {
            "task": TASK,
            "schedule": crontab(minute="*/15"),
            "options": {"expire_seconds": 900},
        }
    }
    cache.clear()
    yield
    cache.clear()


def _status() -> JobStatus:
    [status] = job_statuses(NOW)
    return status


def _alerts(caplog: pytest.LogCaptureFixture) -> list[str]:
    caplog.clear()
    cache.set(LAST_CHECK_CACHE_KEY, NOW - 15 * MINUTE)
    check_jobs(NOW)
    return [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]


@pytest.mark.parametrize(
    ("ago", "succeeded", "failures", "state", "word"),
    [
        # A run was due at 12:00 when it last succeeded 20 minutes ago.
        (20, True, 0, JobState.OK, None),
        (20, True, 2, JobState.FAILING, None),
        (20, False, 0, JobState.NEVER_RAN, None),
        (20, False, 1, JobState.FAILING, None),
        # Over an hour after the run that was due at 11:00.
        (75, True, 0, JobState.LATE, "is late"),
        (75, False, 0, JobState.LATE, "is late"),
        (75, True, 3, JobState.FAILING, "is failing"),
        (75, False, 3, JobState.FAILING, "is failing"),
    ],
)
def test_the_page_and_the_alert_agree(
    caplog: pytest.LogCaptureFixture,
    ago: int,
    succeeded: bool,
    failures: int,
    state: JobState,
    word: str | None,
) -> None:
    since = NOW - ago * MINUTE
    cache.set(since_key(JOB), (since, succeeded))
    if failures:
        cache.set(failures_key(JOB), failures)

    status = _status()
    alerts = _alerts(caplog)

    assert status == JobStatus(
        name=JOB,
        state=state,
        overdue=word is not None,
        since=since,
        succeeded=succeeded,
        failures=failures,
    )
    assert len(alerts) == (word is not None)
    assert word is None or word in alerts[0]


def test_a_job_that_nothing_is_known_about_never_ran() -> None:
    assert _status() == JobStatus(JOB, JobState.NEVER_RAN, False, None, False, 0)


def test_a_job_whose_first_run_failed_is_failing() -> None:
    cache.set(failures_key(JOB), 1)

    assert _status().state is JobState.FAILING


def test_after_a_pause_the_page_gives_the_same_grace_as_the_alert(
    caplog: pytest.LogCaptureFixture,
) -> None:
    cache.set(since_key(JOB), (NOW - 300 * MINUTE, True))
    cache.set(RESUMED_CACHE_KEY, NOW - 15 * MINUTE)

    assert _status().state is JobState.OK
    assert _alerts(caplog) == []


def test_while_beat_is_stopped_the_page_shows_what_no_alert_can() -> None:
    """The check does not run then, so only the page can say it."""
    cache.set(since_key(JOB), (NOW - 75 * MINUTE, True))
    cache.set(LAST_CHECK_CACHE_KEY, NOW - 75 * MINUTE)

    assert _status().state is JobState.LATE


def test_the_page_reads_the_cache_once_and_writes_nothing(
    monkeypatch: pytest.MonkeyPatch, settings: Any
) -> None:
    settings.CELERY_BEAT_SCHEDULE = django_settings.CELERY_BEAT_SCHEDULE
    calls: list[int] = []
    get_many = cache.get_many

    class ReadOnly:
        def get_many(self, keys: list[str]) -> dict[str, Any]:
            calls.append(len(keys))
            return dict(get_many(keys))

    monkeypatch.setattr(scheduled_jobs, "cache", ReadOnly())

    assert len(job_statuses(NOW)) == len(django_settings.CELERY_BEAT_SCHEDULE)
    assert len(calls) == 1


def test_a_web_process_finds_the_time_limit_of_every_task() -> None:
    """It loads only the tasks it sends, so this runs in a new process."""
    script = """
import django
django.setup()
from datetime import UTC, datetime
from celery import current_app
from config import scheduled_jobs, task_counters
assert "apps.accounts.tasks.sweep_sessions" not in current_app.tasks
assert scheduled_jobs.hard_limit("apps.accounts.tasks.sweep_sessions") == 300
for name in task_counters.TASK_NAMES:
    assert scheduled_jobs.hard_limit(name) > 0
"""

    result = _run(["-c", script], LOCAL_DEBUG)

    assert result.returncode == 0, result.stderr
