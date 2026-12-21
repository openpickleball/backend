"""Alerts the maintainers when the public status page's checks stop (#544).

The status page (ADR 0112) shows the results of the Uptime CI workflow in
the public repository openpickleball/status, which a timer workflow there
starts about every 5 minutes. If the timer stops, the page keeps showing
old results. So, while ``STATUS_CHECKS_ALERT_ENABLED`` is on, beat sends
``config.check_status_page_runs`` every 15 minutes, and ``check_runs``
asks GitHub's public API when a check last finished.

- When that is more than ``LATE_AFTER`` ago, it logs one error per run,
  which Sentry (config/sentry.py) turns into an event. The event's
  fingerprint holds the last check's time, so every event of one incident
  joins one issue and the next incident opens a new one.
- A read that fails is a warning, not an alert. The newest check seen is
  remembered in the cache, so reads that fail for over an hour alert too.
  With nothing remembered, the hour counts from the first failed read.

The request needs no token and sends nothing about OPEN's data. No log
line holds any of GitHub's answer except the check's time and the HTTP
status.
"""

import json
import logging
from datetime import UTC, datetime, timedelta
from typing import Final

import sentry_sdk
from django.core.cache import cache

from apps.outbound_http import client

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

# The end of the newest successful check seen, as an aware UTC datetime.
LAST_CHECK_CACHE_KEY: Final = "operations:status-page-last-check"
LAST_CHECK_CACHE_SECONDS: Final = 7 * 24 * 60 * 60

FINGERPRINT: Final = "status-page-checks-late"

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


def _read() -> tuple[datetime | None, str]:
    """The newest check GitHub shows, or None, and how the read went."""
    try:
        response = _get(RUNS_URL)
    except client.OutboundHTTPError as exc:
        # The client's errors are fixed text with a reason code.
        return None, str(exc).rstrip(".") or type(exc).__name__
    if response.status != 200:
        return None, f"status {response.status}"
    found = newest_check(response.body)
    return found, "ok" if found else "no successful run in the answer"


def _remembered() -> datetime | None:
    try:
        return _aware_utc(cache.get(LAST_CHECK_CACHE_KEY))
    except Exception as exc:  # A broken cache must not hide a late timer.
        logger.warning(
            "Status page alert: the cache read failed: %s", type(exc).__name__
        )
        return None


def _remember(last: datetime) -> None:
    try:
        cache.set(LAST_CHECK_CACHE_KEY, last, LAST_CHECK_CACHE_SECONDS)
    except Exception as exc:  # A broken cache must not hide a late timer.
        logger.warning(
            "Status page alert: the cache write failed: %s", type(exc).__name__
        )


def check_runs(now: datetime) -> None:
    """Log an error when no check has finished for more than ``LATE_AFTER``."""
    found, result = _read()
    if found is None:
        logger.warning("Status page alert: the runs could not be read (%s).", result)
    seen = [time for time in (found, _remembered()) if time is not None]
    # Never later than now, so a wrong clock cannot silence later alerts.
    last = min(max(seen, default=now), now)
    _remember(last)
    if now - last <= LATE_AFTER:
        return
    with sentry_sdk.new_scope() as scope:
        scope.fingerprint = [FINGERPRINT, last.isoformat()]
        logger.error(
            "The status page checks look stopped: no finished check since "
            "%s UTC (last read of GitHub: %s).",
            last.strftime("%Y-%m-%d %H:%M"),
            result,
        )
