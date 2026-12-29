"""Reports the scheduled jobs that run late or keep failing (#142, ADR 0169).

Every entry of ``CELERY_BEAT_SCHEDULE`` is watched, a new one included,
with nothing to add here. Two parts share a few keys in the cache:

- **Recording.** Each task that beat sends carries its entry's name. When
  the run ends, the signal receivers in ``config/celery.py`` store the
  time of a success, or count a failure. A run that something else queued,
  such as a replay after a match change, records nothing, so it cannot
  hide a job that beat no longer sends.
- **Checking.** Beat sends ``config.check_scheduled_jobs`` every 15
  minutes, and ``check_jobs`` logs an error for each job whose last
  success is too old. Sentry (``config/sentry.py``) turns the error into an
  event. Its fingerprint holds the job and its last success, so the events
  of one stoppage join one issue, as in ``config/status_page_alert.py``.

The check runs on the worker, so it cannot report a stopped worker or a
stopped beat. The ``worker-heartbeat`` cron monitor in Sentry does that.
After such a pause, each job gets its whole grace time again.

A message here holds the entry's name, times, counts, and an exception's
class. Never an argument, an exception's text, or the task id of the job's
run. The id of the check's own run is on its log line, as on every line
logged in a task, and Sentry tags the event with it.
"""

import logging
from datetime import UTC, datetime, timedelta
from typing import Any, Final

import sentry_sdk
from celery import current_app
from celery.exceptions import SoftTimeLimitExceeded
from django.conf import settings
from django.core.cache import cache

logger = logging.getLogger(__name__)

# The shortest time a run may be overdue. A rating replay can hold the one
# worker for 30 minutes, and the runs of a job that is due each minute are
# dropped meanwhile. That is no reason for an alert.
LATE_AFTER: Final = timedelta(minutes=60)

# With more than this between two checks, the worker or beat was down. The
# check runs every 15 minutes, and a rating replay can hold the worker for
# 30 more, which is no pause. It is less than LATE_AFTER, so a shorter gap
# makes no frequent job late by itself.
PAUSED_AFTER: Final = timedelta(minutes=55)

# How far the worker's clock may be behind beat's. Without it, a daily run
# sent at 03:00 that ends at 02:59:59 on the worker's clock would be due
# again at 03:00 the same day.
CLOCK_SKEW: Final = timedelta(minutes=1)

# How long the times and counts are kept after the last check that read
# them. Much longer than the longest
# wait between two runs of any entry (a test checks it).
STATE_SECONDS: Final = 30 * 24 * 60 * 60

# How often one stoppage is reported again. Each run of the check would
# send 96 events a day, over half of a month's errors in Sentry's free plan
# for one broken job.
REMIND_SECONDS: Final = 24 * 60 * 60

# When the check last ran, and when it first ran after a pause.
LAST_CHECK_CACHE_KEY: Final = "scheduled-jobs:last-check"
RESUMED_CACHE_KEY: Final = "scheduled-jobs:resumed"

FINGERPRINT: Final = "scheduled-job-late"


def since_key(name: str) -> str:
    """The key of an entry's ``(time, succeeded)``.

    The time is its last success, or, with ``succeeded`` False, when OPEN
    began to watch it.
    """
    return f"scheduled-jobs:since:{name}"


def failures_key(name: str) -> str:
    """The key of the number of an entry's failed runs since that time."""
    return f"scheduled-jobs:failures:{name}"


def alerted_key(name: str, since: datetime) -> str:
    """The key that is set while a stoppage has just been reported."""
    return f"scheduled-jobs:alerted:{name}:{since.isoformat()}"


def beat_entry_name(request: Any) -> str | None:
    """The ``CELERY_BEAT_SCHEDULE`` entry that sent a run, or None.

    django-celery-beat puts the name in the ``periodic_task_name`` header
    of every message. An eager run has it in ``request.headers``, a worker
    sets it as an attribute of the request.
    """
    headers = getattr(request, "headers", None) or {}
    name = headers.get("periodic_task_name") or getattr(
        request, "periodic_task_name", None
    )
    if isinstance(name, str) and name in settings.CELERY_BEAT_SCHEDULE:
        return name
    return None


def record_success(name: str, now: datetime) -> None:
    """Store that a run of the entry succeeded. Never raises."""
    try:
        cache.set(since_key(name), (now, True), STATE_SECONDS)
        cache.delete(failures_key(name))
    except Exception as exc:  # Recording must never change the task.
        _not_recorded(name, exc)


def record_failure(name: str) -> None:
    """Count a failed run of the entry. Never raises."""
    try:
        cache.add(failures_key(name), 0, STATE_SECONDS)
        cache.incr(failures_key(name))
    except Exception as exc:  # Recording must never change the task.
        _not_recorded(name, exc)


def _not_recorded(name: str, exc: Exception) -> None:
    logger.warning(
        "The run of the scheduled job %s was not recorded: %s",
        name,
        type(exc).__name__,
    )


def next_due(schedule: Any, after: datetime) -> datetime:
    """The first time a crontab fires after ``after``."""
    start, delta, _ = schedule.remaining_delta(after)
    due: datetime = start + delta
    return due


def hard_limit(task_name: str) -> float:
    """The seconds after which Celery stops a run of the task."""
    limit: float = (
        current_app.tasks[task_name].time_limit or settings.CELERY_TASK_TIME_LIMIT
    )
    return limit


def grace(entry: dict[str, Any]) -> timedelta:
    """How long after its due time a run of the entry may still succeed.

    Beat's message expires after ``expire_seconds``, and the task is
    stopped at its hard time limit, so no run ends later than both
    together.
    """
    limit = hard_limit(entry["task"])
    longest = timedelta(seconds=entry["options"]["expire_seconds"] + limit)
    return max(LATE_AFTER, longest)


def _resumed(now: datetime) -> datetime | None:
    """When the checks last resumed after a pause, if that is known."""
    last = cache.get(LAST_CHECK_CACHE_KEY)
    cache.set(LAST_CHECK_CACHE_KEY, now, STATE_SECONDS)
    if last is None or now - last > PAUSED_AFTER:
        cache.set(RESUMED_CACHE_KEY, now, STATE_SECONDS)
        return now
    resumed: datetime | None = cache.get(RESUMED_CACHE_KEY)
    return resumed


def _check_entry(
    name: str, entry: dict[str, Any], now: datetime, resumed: datetime | None
) -> None:
    state = cache.get(since_key(name))
    if state is None:
        # Watching starts now. add(), so that a success stored since the
        # read stays.
        cache.add(since_key(name), (now, False), STATE_SECONDS)
        return
    # Renewed, so that a job broken for longer than that stays one stoppage.
    cache.touch(since_key(name), STATE_SECONDS)
    cache.touch(failures_key(name), STATE_SECONDS)
    since, succeeded = state
    due = next_due(entry["schedule"], since + CLOCK_SKEW)
    if resumed is not None:
        due = max(due, resumed)
    if now <= due + grace(entry):
        return
    # Read before the mark is set: an error here must not lose the alert.
    failures = cache.get(failures_key(name), 0)
    if cache.add(alerted_key(name, since), True, REMIND_SECONDS):
        _alert(name, since, succeeded, failures)


def _alert(name: str, since: datetime, succeeded: bool, failures: int) -> None:
    """Log the error of the stoppage that began after ``since``."""
    start = "since" if succeeded else "since OPEN began to watch it at"
    time = since.astimezone(UTC).strftime("%Y-%m-%d %H:%M")
    with sentry_sdk.new_scope() as scope:
        scope.fingerprint = [FINGERPRINT, name, since.isoformat()]
        if failures > 0:
            logger.error(
                "The scheduled job %s is failing: no run has succeeded %s %s UTC, "
                "and %d failed since.",
                name,
                start,
                time,
                failures,
            )
        else:
            logger.error(
                "The scheduled job %s is late: no run has succeeded %s %s UTC.",
                name,
                start,
                time,
            )


def check_jobs(now: datetime) -> None:
    """Log an error for each scheduled job that is late or keeps failing."""
    try:
        resumed = _resumed(now)
    except SoftTimeLimitExceeded:
        raise
    except Exception as exc:
        logger.error("The scheduled jobs could not be checked: %s", type(exc).__name__)
        return
    for name, entry in settings.CELERY_BEAT_SCHEDULE.items():
        try:
            _check_entry(name, entry, now, resumed)
        except SoftTimeLimitExceeded:
            # An Exception too. Caught here, the hard limit would follow and
            # kill the worker process.
            raise
        except Exception as exc:  # One bad entry must not hide the others.
            logger.error(
                "The scheduled job %s could not be checked: %s",
                name,
                type(exc).__name__,
            )
