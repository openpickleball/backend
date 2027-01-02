"""Alerts the maintainers when the public status page's checks stop (#544).

The status page (ADR 0112) shows the results of the Uptime CI workflow in
the public repository openpickleball/status, which a timer workflow there
starts about every 5 minutes. If the timer stops, the page keeps showing
old results. So, while ``STATUS_CHECKS_ALERT_ENABLED`` is on, beat sends
``config.check_status_page_runs`` every 15 minutes, and ``check_runs``
asks GitHub's public API when a check last succeeded. A check that
finished but failed does not count.

- When that is more than ``LATE_AFTER`` ago, it logs one error per run,
  which Sentry (config/sentry.py) turns into an event. The event's
  fingerprint holds the last successful check's time, so the events that
  name the same check join one issue.
- A failed read is a warning. The newest successful check seen is
  remembered in the cache and grows older meanwhile. Once it is more than
  ``LATE_AFTER`` old, a failed read alerts too, even the first one: for
  example, when a gap of nearly 50 minutes is followed by a failed read.
- With no check known at all, the hour counts from the first failed read.
  That time is kept apart from the checks' times and dropped once a real
  check is known, so it never passes for one. An alert that rests on it
  says so and has its own fingerprint. So one stoppage opens a second
  issue when a later read shows the real last check.
- Both times are kept for ``CACHE_SECONDS`` and renewed by each run that
  uses them, so after a longer pause of the task nothing old counts.

The request needs no token and sends nothing about OPEN's data. No log
line holds any of GitHub's answer except the check's time and the HTTP
status.
"""

import json
import logging
from datetime import UTC, datetime, timedelta
from typing import Final

import sentry_sdk
from celery.exceptions import SoftTimeLimitExceeded
from django.core.cache import cache

from apps.outbound_http import client
from config import service_calls
from config.service_calls import Result, Service

logger = logging.getLogger(__name__)

# The newest runs of the workflow that checks every component. Ten runs
# are about 150 KB, well under OUTBOUND_HTTP_MAX_RESPONSE_BYTES.
RUNS_URL: Final = (
    "https://api.github.com/repos/openpickleball/status/actions/workflows/"
    "uptime.yml/runs?per_page=10"
)
# GitHub creates some runs late, and the timer then goes on by itself. The
# longest gap of the day measured for #544 was 49.3 minutes.
LATE_AFTER: Final = timedelta(minutes=60)

# How far ahead of our clock a check's time may be. A later one is wrong
# and does not count.
CLOCK_SKEW: Final = timedelta(minutes=5)

# The end of the newest successful check seen, as an aware UTC datetime.
LAST_CHECK_CACHE_KEY: Final = "operations:status-page-last-check"
# The first failed read of a spell in which no check is known. Never the
# time of a check.
UNREADABLE_SINCE_CACHE_KEY: Final = "operations:status-page-unreadable-since"
# How long either time is kept after the last run that used it. Longer than
# LATE_AFTER and a few missed runs, and short, so that one failed read
# after a long pause does not alert from an old time.
CACHE_SECONDS: Final = 2 * 60 * 60

FINGERPRINT: Final = "status-page-checks-late"
UNREADABLE_FINGERPRINT: Final = "status-page-checks-unreadable"

_HEADERS: Final = {
    "Accept": "application/vnd.github+json",
    # GitHub refuses a request without one.
    "User-Agent": "open-backend",
    "X-GitHub-Api-Version": "2022-11-28",
}


def _get(url: str) -> client.OutboundResponse:
    """The one request, which tests replace."""
    return client.request("GET", url, headers=_HEADERS)


def _aware_utc(value: object) -> datetime | None:
    """``value`` in UTC when it is an aware datetime, or None."""
    if not isinstance(value, datetime) or value.utcoffset() is None:
        return None
    try:
        return value.astimezone(UTC)
    except OverflowError:
        return None


def _end_of(run: object) -> datetime | None:
    """When a run finished, or None unless it succeeded.

    ``updated_at`` is when the run ended. ``created_at`` would hide a run
    whose job GitHub started late.
    """
    if (
        not isinstance(run, dict)
        or run.get("status") != "completed"
        or run.get("conclusion") != "success"
    ):
        return None
    ended = run.get("updated_at")
    if not isinstance(ended, str):
        return None
    try:
        return _aware_utc(datetime.fromisoformat(ended))
    except ValueError:
        return None


def newest_check(body: bytes) -> datetime | None:
    """When the newest successful run in GitHub's answer finished, in UTC.

    None when the answer cannot be read or holds no such run.
    """
    try:
        answer = json.loads(body)
    except (ValueError, RecursionError):
        return None
    runs = answer.get("workflow_runs") if isinstance(answer, dict) else None
    if not isinstance(runs, list):
        return None
    return max((end for run in runs if (end := _end_of(run))), default=None)


def _result(response: client.OutboundResponse) -> Result:
    """How GitHub answered, for the Services tab (#820).

    GitHub also answers a request over its limit with 403.
    """
    if response.status == 403 and (
        response.headers.get("x-ratelimit-remaining") == "0"
        or "retry-after" in response.headers
    ):
        return Result.RATE_LIMITED
    return service_calls.result_of_status(response.status)


def _counted_get(url: str) -> client.OutboundResponse:
    """``_get``, counted whatever the answer says about the checks."""
    began = service_calls.clock()
    failure: Exception | None = None
    try:
        response = _get(url)
    except (client.OutboundHTTPError, SoftTimeLimitExceeded) as error:
        failure = error
    took = service_calls.clock() - began
    if failure is None:
        result: Result | None = _result(response)
    elif isinstance(failure, SoftTimeLimitExceeded):
        result = Result.TIMEOUT
    else:
        result = service_calls.result_of_outbound_error(failure)
    service_calls.record_at_end(Service.STATUS_CHECKS, result, took)
    if failure is not None:
        raise failure
    return response


def _read(now: datetime) -> tuple[datetime | None, str]:
    """The newest check GitHub shows, or None, and how the read went."""
    try:
        response = _counted_get(RUNS_URL)
    except client.OutboundHTTPError as exc:
        # The client's errors are fixed text with a reason code.
        return None, str(exc).rstrip(".") or type(exc).__name__
    except SoftTimeLimitExceeded:
        # The client's total timeout does not cover the name lookup.
        return None, "the task's time limit passed"
    if response.status != 200:
        return None, f"status {response.status}"
    found = newest_check(response.body)
    if found is None:
        return None, "no successful run in the answer"
    if found > now + CLOCK_SKEW:
        return None, "a run's time is in the future"
    return found, "ok"


def _load(key: str, now: datetime) -> datetime | None:
    """The time stored under ``key``, or None without a usable one."""
    try:
        stored = _aware_utc(cache.get(key))
    except Exception as exc:  # A broken cache must not hide a late timer.
        logger.warning(
            "Status page alert: the cache read failed: %s", type(exc).__name__
        )
        return None
    return stored if stored is not None and stored <= now + CLOCK_SKEW else None


def _store(key: str, time: datetime, *, forget: str | None = None) -> None:
    """Store ``time`` under ``key``, and delete ``forget``."""
    try:
        cache.set(key, time, CACHE_SECONDS)
        if forget is not None:
            cache.delete(forget)
    except Exception as exc:  # A broken cache must not hide a late timer.
        logger.warning(
            "Status page alert: the cache write failed: %s", type(exc).__name__
        )


def _alert(message: str, fingerprint: str, since: datetime, result: str) -> None:
    """Log ``message`` as the error of the incident that began at ``since``."""
    with sentry_sdk.new_scope() as scope:
        scope.fingerprint = [fingerprint, since.isoformat()]
        logger.error(message, since.strftime("%Y-%m-%d %H:%M"), result)


def check_runs(now: datetime) -> None:
    """Log an error when no check has succeeded for more than ``LATE_AFTER``."""
    found, result = _read(now)
    if found is None:
        logger.warning("Status page alert: the runs could not be read (%s).", result)
    known = [
        time for time in (found, _load(LAST_CHECK_CACHE_KEY, now)) if time is not None
    ]
    if known:
        last = max(known)
        # A later spell with no check known counts from its own start.
        _store(LAST_CHECK_CACHE_KEY, last, forget=UNREADABLE_SINCE_CACHE_KEY)
        if now - last > LATE_AFTER:
            _alert(
                "The status page checks look stopped: no finished check since "
                "%s UTC has succeeded (last read of GitHub: %s).",
                FINGERPRINT,
                last,
                result,
            )
        return
    since = _load(UNREADABLE_SINCE_CACHE_KEY, now) or now
    _store(UNREADABLE_SINCE_CACHE_KEY, since)
    if now - since > LATE_AFTER:
        _alert(
            "The status page checks may have stopped: OPEN has not been able to "
            "read a successful check since %s UTC (last read of GitHub: %s).",
            UNREADABLE_FINGERPRINT,
            since,
            result,
        )
