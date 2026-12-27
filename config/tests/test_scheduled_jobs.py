"""The alert for a late or failing scheduled job (#142, ADR 0169).

``config.check_scheduled_jobs`` looks at every entry of
``CELERY_BEAT_SCHEDULE`` every 15 minutes and logs one error when a job
has not succeeded in time. The times of the last successes are in the
cache, stored by the Celery signals of the runs beat sent.
``test_sentry.py`` checks what reaches Sentry. Made-up data only.
"""

import logging
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any

import pytest
import sentry_sdk
from billiard.einfo import ExceptionInfo
from celery import shared_task
from celery.exceptions import SoftTimeLimitExceeded, TimeLimitExceeded
from celery.schedules import crontab
from celery.signals import task_failure
from celery.worker.request import Request
from django.conf import settings as django_settings
from django.core.cache import cache

from config import celery_app, scheduled_jobs
from config.celery import check_scheduled_jobs
from config.scheduled_jobs import (
    LAST_CHECK_CACHE_KEY,
    LATE_AFTER,
    PAUSED_AFTER,
    RESUMED_CACHE_KEY,
    STATE_SECONDS,
    alerted_key,
    beat_entry_name,
    check_jobs,
    failures_key,
    record_failure,
    record_success,
    since_key,
)

LOGGER = "config.scheduled_jobs"
NOW = datetime(2026, 12, 21, 12, 11, tzinfo=UTC)
MINUTE = timedelta(minutes=1)
DAY = timedelta(days=1)
SECRET = "robin.quillfeather@example.org"
ENTRIES = sorted(django_settings.CELERY_BEAT_SCHEDULE)

QUARTER = "made-up-quarter-hourly"
DAILY = "made-up-daily"
TASK = "config.tests.made_up_job"


@shared_task(name=TASK, soft_time_limit=240, time_limit=300)
def made_up_job(outcome: str = "ok") -> str:
    if outcome != "ok":
        raise RuntimeError(f"made-up failure for {outcome}")
    return outcome


@pytest.fixture(autouse=True)
def empty_cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def jobs(settings: Any) -> dict[str, dict[str, Any]]:
    """Two made-up jobs in place of the real schedule."""
    schedule: dict[str, dict[str, Any]] = {
        QUARTER: {
            "task": TASK,
            "schedule": crontab(minute="*/15"),
            "options": {"expire_seconds": 900},
        },
        DAILY: {
            "task": TASK,
            "schedule": crontab(hour=3, minute=0),
            "options": {"expire_seconds": 3600},
        },
    }
    settings.CELERY_BEAT_SCHEDULE = schedule
    return schedule


@pytest.fixture
def one_job(jobs: dict[str, dict[str, Any]]) -> str:
    """Only the job that runs each quarter of an hour."""
    del jobs[DAILY]
    return QUARTER


@pytest.fixture
def daily_job(jobs: dict[str, dict[str, Any]]) -> str:
    del jobs[QUARTER]
    return DAILY


@pytest.fixture
def fingerprints() -> Iterator[list[list[str] | None]]:
    """The scope's fingerprint at each error record, as Sentry would read it."""
    seen: list[list[str] | None] = []

    class Spy(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            seen.append(sentry_sdk.get_current_scope()._fingerprint)

    handler = Spy(level=logging.ERROR)
    log = logging.getLogger(LOGGER)
    log.addHandler(handler)
    yield seen
    log.removeHandler(handler)


def _running(now: datetime) -> None:
    """The check itself has run without a pause up to ``now``."""
    cache.set(LAST_CHECK_CACHE_KEY, now - 15 * MINUTE)


def _check(now: datetime) -> None:
    _running(now)
    check_jobs(now)


def _errors(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [
        r.getMessage()
        for r in caplog.records
        if r.name == LOGGER and r.levelno == logging.ERROR
    ]


def _warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [
        r.getMessage()
        for r in caplog.records
        if r.name == LOGGER and r.levelno == logging.WARNING
    ]


def _beat_run(name: str, *args: str) -> None:
    """Run the made-up task as beat sends it, whatever its outcome."""
    made_up_job.apply(args=args, headers={"periodic_task_name": name}, throw=False)


# Late -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("after", "late"),
    [
        (timedelta(0), False),
        (60 * MINUTE, False),
        (timedelta(minutes=60, seconds=1), True),
        (10 * DAY, True),
    ],
)
def test_a_frequent_job_is_late_an_hour_after_its_run_was_due(
    one_job: str, caplog: pytest.LogCaptureFixture, after: timedelta, late: bool
) -> None:
    # It last succeeded at 10:47, so the next run was due at 11:00.
    record_success(one_job, datetime(2026, 12, 21, 10, 47, tzinfo=UTC))

    _check(datetime(2026, 12, 21, 11, 0, tzinfo=UTC) + after)

    assert _errors(caplog) == (
        [
            f"The scheduled job {one_job} is late: no run has succeeded since "
            "2026-12-21 10:47 UTC."
        ]
        if late
        else []
    )


@pytest.mark.parametrize(
    ("seconds", "late"),
    # A run may start an hour late (expire_seconds) and take 5 minutes.
    [(3600 + 300, False), (3600 + 300 + 1, True)],
)
def test_a_daily_job_is_late_once_no_run_that_was_sent_can_still_end(
    daily_job: str, caplog: pytest.LogCaptureFixture, seconds: int, late: bool
) -> None:
    record_success(daily_job, datetime(2026, 12, 20, 3, 0, 5, tzinfo=UTC))

    _check(datetime(2026, 12, 21, 3, 0, tzinfo=UTC) + timedelta(seconds=seconds))

    assert len(_errors(caplog)) == int(late)


def test_a_daily_job_that_started_late_is_not_late(
    daily_job: str, caplog: pytest.LogCaptureFixture
) -> None:
    # It ended 64 minutes after it was sent. The next is due the next day.
    record_success(daily_job, datetime(2026, 12, 20, 4, 4, tzinfo=UTC))

    _check(datetime(2026, 12, 21, 4, 5, tzinfo=UTC))

    assert _errors(caplog) == []


def test_a_long_replay_that_holds_the_worker_does_not_alert(
    one_job: str, jobs: dict[str, dict[str, Any]], caplog: pytest.LogCaptureFixture
) -> None:
    # A replay can hold the one worker for 30 minutes, and the runs that
    # beat sends meanwhile each minute are dropped.
    jobs[one_job]["schedule"] = crontab()
    jobs[one_job]["options"] = {"expire_seconds": 55}
    record_success(one_job, NOW - 31 * MINUTE)

    _check(NOW)

    assert _errors(caplog) == []


def test_the_floor_is_one_hour() -> None:
    assert timedelta(minutes=60) == LATE_AFTER


def test_a_task_without_its_own_limit_gets_the_limit_of_every_task(
    daily_job: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(made_up_job, "time_limit", None)
    record_success(daily_job, datetime(2026, 12, 20, 3, 0, 5, tzinfo=UTC))
    limit = django_settings.CELERY_TASK_TIME_LIMIT
    latest = datetime(2026, 12, 21, 4, 0, tzinfo=UTC) + timedelta(seconds=limit)

    _check(latest)
    assert _errors(caplog) == []

    _check(latest + timedelta(seconds=1))
    assert len(_errors(caplog)) == 1


def test_a_late_job_is_reported_through_the_real_task(
    one_job: str, caplog: pytest.LogCaptureFixture
) -> None:
    since = datetime.now(UTC) - timedelta(hours=3)
    record_success(one_job, since)
    _running(datetime.now(UTC))

    assert check_scheduled_jobs.delay().get() is None

    assert _errors(caplog) == [
        f"The scheduled job {one_job} is late: no run has succeeded since "
        f"{since:%Y-%m-%d %H:%M} UTC."
    ]


# Failing --------------------------------------------------------------------


def test_a_failing_job_is_reported_through_the_real_task_and_signals(
    one_job: str, caplog: pytest.LogCaptureFixture
) -> None:
    since = datetime.now(UTC) - timedelta(hours=3)
    record_success(one_job, since)
    for _ in range(3):
        _beat_run(one_job, SECRET)
    _running(datetime.now(UTC))
    caplog.clear()

    assert check_scheduled_jobs.delay().get() is None

    assert _errors(caplog) == [
        f"The scheduled job {one_job} is failing: no run has succeeded since "
        f"{since:%Y-%m-%d %H:%M} UTC, and 3 failed since."
    ]
    assert SECRET not in caplog.text


def test_a_job_that_succeeds_through_the_real_task_is_not_reported(
    one_job: str, caplog: pytest.LogCaptureFixture
) -> None:
    record_success(one_job, datetime.now(UTC) - timedelta(hours=3))
    _beat_run(one_job, SECRET)
    before = datetime.now(UTC)

    _beat_run(one_job)

    since, succeeded = cache.get(since_key(one_job))
    assert before <= since <= datetime.now(UTC)
    assert since.utcoffset() == timedelta(0)
    assert succeeded is True
    assert cache.get(failures_key(one_job)) is None
    _running(datetime.now(UTC))
    check_scheduled_jobs.delay().get()
    assert _errors(caplog) == []


def test_a_job_that_fails_now_and_then_is_not_reported(
    one_job: str, caplog: pytest.LogCaptureFixture
) -> None:
    for quarter in range(12):
        now = NOW + quarter * 15 * MINUTE
        if quarter % 2:
            record_failure(one_job)
        else:
            record_success(one_job, now)
        _check(now)

    assert _errors(caplog) == []


def test_a_run_stopped_at_its_hard_time_limit_counts_once(one_job: str) -> None:
    # Celery calls both handlers for such a run, in the worker's parent
    # process, and each sends task_failure. A real worker showed the same.
    headers, properties, body, _ = celery_app.amqp.as_task_v2("made-up-id", TASK)
    message = SimpleNamespace(
        headers={**headers, "periodic_task_name": one_job},
        properties=properties,
        body=body,
        payload=body,
        delivery_info={},
    )
    request = Request(message, app=celery_app, decoded=True)
    signals: list[Any] = []

    def count(**kwargs: Any) -> None:
        signals.append(kwargs["exception"])

    task_failure.connect(count)
    try:
        request.on_timeout(soft=False, timeout=300)
        try:
            raise TimeLimitExceeded(300)
        except TimeLimitExceeded:
            request.on_failure(ExceptionInfo())
    finally:
        task_failure.disconnect(count)

    assert len(signals) == 2
    assert cache.get(failures_key(one_job)) == 1


# One alert for each stoppage -------------------------------------------------


def test_one_stoppage_has_one_fingerprint_and_the_next_has_another(
    one_job: str, fingerprints: list[list[str]]
) -> None:
    first, second = NOW, NOW + 3 * DAY
    record_success(one_job, first)
    _check(first + 2 * 60 * MINUTE)
    # A day later the cache has dropped the mark.
    cache.delete(alerted_key(one_job, first))
    _check(first + 2 * DAY)
    record_success(one_job, second)
    _check(second + 2 * 60 * MINUTE)

    assert fingerprints == [
        ["scheduled-job-late", one_job, first.isoformat()],
        ["scheduled-job-late", one_job, first.isoformat()],
        ["scheduled-job-late", one_job, second.isoformat()],
    ]


def test_the_fingerprint_does_not_leak_to_later_events(one_job: str) -> None:
    before = sentry_sdk.get_current_scope()._fingerprint
    record_success(one_job, NOW - DAY)

    _check(NOW)

    assert sentry_sdk.get_current_scope()._fingerprint == before


def test_a_stoppage_is_repeated_only_once_a_day(
    one_job: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    added: list[tuple[str, Any]] = []
    real_add = cache.add

    def add(key: str, value: Any, timeout: Any = None) -> bool:
        stored = real_add(key, value, timeout)
        if stored:
            added.append((key, timeout))
        return stored

    monkeypatch.setattr(cache, "add", add)
    record_success(one_job, NOW - DAY)
    for quarter in range(20):
        _check(NOW + quarter * 15 * MINUTE)

    assert len(_errors(caplog)) == 1
    [(key, timeout)] = added
    assert timeout == 24 * 60 * 60
    # The cache drops the mark after a day.
    cache.delete(key)
    _check(NOW + DAY)
    assert len(_errors(caplog)) == 2


def test_two_jobs_that_stopped_together_are_both_reported(
    jobs: dict[str, dict[str, Any]], caplog: pytest.LogCaptureFixture
) -> None:
    for name in jobs:
        record_success(name, NOW - 3 * DAY)

    _check(NOW)

    assert len(_errors(caplog)) == 2


# After a pause, a cleared cache, or a new entry -------------------------------


def test_a_worker_that_comes_back_gets_time_to_catch_up(
    one_job: str, caplog: pytest.LogCaptureFixture
) -> None:
    record_success(one_job, NOW - 5 * 60 * MINUTE)
    cache.set(LAST_CHECK_CACHE_KEY, NOW - 5 * 60 * MINUTE)

    check_jobs(NOW)
    for quarter in range(1, 5):
        check_jobs(NOW + quarter * 15 * MINUTE)
    assert _errors(caplog) == []

    # The job itself did not come back.
    check_jobs(NOW + 75 * MINUTE)
    assert len(_errors(caplog)) == 1


@pytest.mark.parametrize(
    ("gap", "paused"),
    [(PAUSED_AFTER, False), (PAUSED_AFTER + timedelta(seconds=1), True)],
)
def test_only_a_gap_of_more_than_55_minutes_is_a_pause(
    one_job: str, caplog: pytest.LogCaptureFixture, gap: timedelta, paused: bool
) -> None:
    assert timedelta(minutes=55) == PAUSED_AFTER
    record_success(one_job, NOW - DAY)
    cache.set(LAST_CHECK_CACHE_KEY, NOW - gap)

    check_jobs(NOW)

    assert cache.get(LAST_CHECK_CACHE_KEY) == NOW
    assert cache.get(RESUMED_CACHE_KEY) == (NOW if paused else None)
    assert len(_errors(caplog)) == int(not paused)


def test_an_empty_cache_starts_to_watch_and_does_not_alert(
    one_job: str, caplog: pytest.LogCaptureFixture
) -> None:
    check_jobs(NOW)

    assert _errors(caplog) == []
    assert cache.get(since_key(one_job)) == (NOW, False)


def test_a_job_never_seen_to_succeed_says_since_when_open_watches(
    one_job: str, caplog: pytest.LogCaptureFixture
) -> None:
    _check(NOW)
    _check(NOW + 90 * MINUTE)
    record_failure(one_job)
    cache.delete(alerted_key(one_job, NOW))
    _check(NOW + 105 * MINUTE)

    assert _errors(caplog) == [
        f"The scheduled job {one_job} is late: no run has succeeded since OPEN "
        "began to watch it at 2026-12-21 12:11 UTC.",
        f"The scheduled job {one_job} is failing: no run has succeeded since OPEN "
        "began to watch it at 2026-12-21 12:11 UTC, and 1 failed since.",
    ]


def test_a_success_stored_during_the_check_is_not_overwritten(
    one_job: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    success = NOW + MINUTE
    real_get = cache.get

    def get(key: str, *args: Any) -> Any:
        found = real_get(key, *args)
        if key == since_key(one_job) and found is None:
            record_success(one_job, success)
        return found

    monkeypatch.setattr(cache, "get", get)
    check_jobs(NOW)
    monkeypatch.undo()

    assert cache.get(since_key(one_job)) == (success, True)


# Which runs count -------------------------------------------------------------


def test_a_run_that_beat_did_not_send_records_nothing(one_job: str) -> None:
    made_up_job.apply()
    made_up_job.apply(args=(SECRET,), throw=False)

    assert cache.get(since_key(one_job)) is None
    assert cache.get(failures_key(one_job)) is None


@pytest.mark.parametrize(
    ("request_", "name"),
    [
        # An eager run holds the message's headers.
        (SimpleNamespace(headers={"periodic_task_name": QUARTER}), QUARTER),
        # A worker sets them as attributes of the request.
        (SimpleNamespace(headers=None, periodic_task_name=QUARTER), QUARTER),
        (SimpleNamespace(headers={"other": "1"}, periodic_task_name=QUARTER), QUARTER),
        (SimpleNamespace(headers=None), None),
        (SimpleNamespace(), None),
        # An entry that is only a row in the database.
        (SimpleNamespace(headers={"periodic_task_name": "made-up-gone"}), None),
        (SimpleNamespace(headers={"periodic_task_name": [QUARTER]}), None),
    ],
)
def test_the_entry_is_read_from_the_message(
    one_job: str, request_: Any, name: str | None
) -> None:
    assert beat_entry_name(request_) == name


def test_an_unknown_name_records_nothing(
    one_job: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    recorded: list[str] = []
    monkeypatch.setattr(
        scheduled_jobs, "record_success", lambda name, now: recorded.append(name)
    )
    monkeypatch.setattr(scheduled_jobs, "record_failure", recorded.append)

    _beat_run("made-up-gone")
    _beat_run("made-up-gone", SECRET)
    assert recorded == []

    _beat_run(one_job)
    _beat_run(one_job, SECRET)
    assert recorded == [one_job, one_job]


# When something breaks --------------------------------------------------------


class BrokenCache:
    def __getattr__(self, name: str) -> Any:
        def fail(*args: Any, **kwargs: Any) -> Any:
            raise ConnectionError(SECRET)

        return fail


@pytest.fixture
def broken_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(scheduled_jobs, "cache", BrokenCache())


@pytest.mark.usefixtures("broken_cache")
def test_a_broken_cache_does_not_change_a_task(
    one_job: str, caplog: pytest.LogCaptureFixture
) -> None:
    good = made_up_job.apply(headers={"periodic_task_name": one_job})
    bad = made_up_job.apply(
        args=(SECRET,), headers={"periodic_task_name": one_job}, throw=False
    )

    assert good.get() == "ok"
    assert isinstance(bad.result, RuntimeError)

    assert (
        _warnings(caplog)
        == [f"The run of the scheduled job {one_job} was not recorded: ConnectionError"]
        * 2
    )
    assert all(SECRET not in r.getMessage() for r in caplog.records if r.name == LOGGER)


@pytest.mark.usefixtures("broken_cache", "one_job")
def test_a_check_without_a_cache_logs_one_error(
    caplog: pytest.LogCaptureFixture,
) -> None:
    check_jobs(NOW)

    assert _errors(caplog) == [
        "The scheduled jobs could not be checked: ConnectionError"
    ]
    assert SECRET not in caplog.text


def test_one_entry_that_cannot_be_checked_does_not_hide_the_others(
    jobs: dict[str, dict[str, Any]], caplog: pytest.LogCaptureFixture
) -> None:
    jobs[QUARTER]["task"] = "config.tests.no_such_task"
    for name in jobs:
        record_success(name, NOW - 3 * DAY)

    _check(NOW)

    unchecked, late = _errors(caplog)
    assert unchecked == (
        f"The scheduled job {QUARTER} could not be checked: NotRegistered"
    )
    assert late.startswith(f"The scheduled job {DAILY} is late: ")


@pytest.mark.parametrize("key", [LAST_CHECK_CACHE_KEY, since_key(QUARTER)])
def test_the_tasks_time_limit_ends_the_check(
    one_job: str, monkeypatch: pytest.MonkeyPatch, key: str
) -> None:
    real_get = cache.get

    def get(asked: str, *args: Any) -> Any:
        if asked == key:
            raise SoftTimeLimitExceeded
        return real_get(asked, *args)

    monkeypatch.setattr(cache, "get", get)

    with pytest.raises(SoftTimeLimitExceeded):
        check_jobs(NOW)


# Every entry of the real schedule ----------------------------------------------


@pytest.fixture
def real_tasks() -> None:
    """Every task of the project is known, as in a worker."""
    celery_app.loader.import_default_modules()


@pytest.mark.usefixtures("real_tasks")
@pytest.mark.parametrize("name", ENTRIES)
def test_every_entry_is_reported_when_it_stops(
    name: str, caplog: pytest.LogCaptureFixture
) -> None:
    since = NOW - timedelta(days=9)
    for entry in ENTRIES:
        record_success(entry, since if entry == name else NOW)

    _check(NOW)

    assert _errors(caplog) == [
        f"The scheduled job {name} is late: no run has succeeded since "
        "2026-12-12 12:11 UTC."
    ]


@pytest.mark.usefixtures("real_tasks")
@pytest.mark.parametrize("name", ENTRIES)
def test_every_entry_is_reported_before_its_state_is_dropped(name: str) -> None:
    entry = django_settings.CELERY_BEAT_SCHEDULE[name]
    due = scheduled_jobs.next_due(entry["schedule"], NOW)
    # The longest wait of any day of the year.
    longest = max(
        scheduled_jobs.next_due(entry["schedule"], NOW + day * DAY) - (NOW + day * DAY)
        for day in range(366)
    )

    assert due > NOW
    late_after = longest + scheduled_jobs.grace(entry)
    assert late_after < timedelta(seconds=STATE_SECONDS) / 2


@pytest.mark.usefixtures("real_tasks")
def test_a_new_entry_is_watched_without_any_other_change(
    settings: Any, caplog: pytest.LogCaptureFixture
) -> None:
    settings.CELERY_BEAT_SCHEDULE = {
        **settings.CELERY_BEAT_SCHEDULE,
        "made-up-new-entry": {
            "task": TASK,
            "schedule": crontab(minute=5),
            "options": {"expire_seconds": 3600},
        },
    }
    for quarter in range(11):
        now = NOW + quarter * 15 * MINUTE
        for entry in ENTRIES:
            record_success(entry, now)
        _check(now)

    [message] = _errors(caplog)
    assert message.startswith("The scheduled job made-up-new-entry is late: ")


def test_the_time_does_not_depend_on_the_zone(
    one_job: str, caplog: pytest.LogCaptureFixture
) -> None:
    zone = timezone(timedelta(hours=-5))
    record_success(one_job, (NOW - 3 * 60 * MINUTE).astimezone(zone))

    _check(NOW.astimezone(zone))

    [message] = _errors(caplog)
    assert "since 2026-12-21 09:11 UTC." in message


# The task ---------------------------------------------------------------------


def test_the_task_has_its_name_queue_and_time_limits() -> None:
    name = "config.check_scheduled_jobs"
    assert check_scheduled_jobs.name == name
    assert celery_app.tasks[name] == check_scheduled_jobs
    assert celery_app.amqp.router.route({}, name)["queue"].name == "default"
    assert check_scheduled_jobs.soft_time_limit == 45
    assert check_scheduled_jobs.time_limit == 60


def test_beat_sends_it_every_fifteen_minutes() -> None:
    assert django_settings.CELERY_BEAT_SCHEDULE["check-scheduled-jobs"] == {
        "task": "config.check_scheduled_jobs",
        "schedule": crontab(minute="11-59/15"),
        "options": {"expire_seconds": 900},
    }


def test_the_state_is_kept_for_thirty_days(
    one_job: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    kept: dict[str, Any] = {}
    real_set, real_add = cache.set, cache.add

    def set_(key: str, value: Any, timeout: Any = None) -> None:
        kept[key] = timeout
        real_set(key, value, timeout)

    def add(key: str, value: Any, timeout: Any = None) -> bool:
        kept[key] = timeout
        return bool(real_add(key, value, timeout))

    monkeypatch.setattr(cache, "set", set_)
    monkeypatch.setattr(cache, "add", add)

    check_jobs(NOW)
    record_failure(one_job)
    assert kept == dict.fromkeys(
        [
            LAST_CHECK_CACHE_KEY,
            RESUMED_CACHE_KEY,
            since_key(one_job),
            failures_key(one_job),
        ],
        30 * 24 * 60 * 60,
    )
    kept.clear()
    record_success(one_job, NOW)
    assert kept == {since_key(one_job): 30 * 24 * 60 * 60}
