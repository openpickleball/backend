"""An error when failed token exchanges jump (issue #945, ADR 0189).

Only OPEN's own MCP server calls ``/oauth/exchange/``, so many failures mean
that its secret is wrong, that it has a defect, or that somebody tries tokens.
The Security tab warns too, but nobody looks at it all day. So this logs an
error, which Sentry turns into an issue, with the tab's own rule: at least
``SECURITY_SPIKE_LEAST`` in one hour, and more than ``SECURITY_SPIKE_FACTOR``
times the top of what is usual at that hour of the day. ``docs/runbook.md``
says what to do.

It knows counts and fixed reasons only, so the message names no player, token,
or address. It never says "token" before another word: the log would hide that
word (``config.sentry``).
"""

import logging
from datetime import UTC, datetime, timedelta
from typing import Final

import sentry_sdk
from django.core.cache import cache

from config import security_counts
from config.security_counts import Kind

logger = logging.getLogger(__name__)

FINGERPRINT: Final = "token-exchange-failures"
_HOUR: Final = timedelta(hours=1)
# Longer than an hour is read.
_TOLD_SECONDS: Final = 3 * 3600


def check_failed_exchanges(now: datetime) -> None:
    """Log one error for each hour with a jump: the running hour, and the one
    before, whose end no earlier check saw."""
    hour = now.astimezone(UTC).replace(minute=0, second=0, microsecond=0)
    for start in (hour - _HOUR, hour):
        _check_hour(start, now)


def _check_hour(start: datetime, now: datetime) -> None:
    # apps.operations reads this app's models, so import it only when needed.
    from apps.operations import services
    from apps.operations.collectors import SECURITY_TOTALS
    from apps.operations.thresholds import SECURITY_SPIKE_FACTOR, SECURITY_SPIKE_LEAST

    prefix = f"{Kind.TOKEN_EXCHANGES}:"
    reasons = {
        name.removeprefix(prefix): count
        for name, count in security_counts.read_hour(start.timestamp()).items()
        if name.startswith(prefix)
    }
    total = sum(reasons.values())
    if total < SECURITY_SPIKE_LEAST:
        return
    metric = SECURITY_TOTALS[Kind.TOKEN_EXCHANGES].name
    usual = services.read_usual([metric], now).get((metric, start.hour))
    high = 0 if usual is None else usual[1]
    if total <= SECURITY_SPIKE_FACTOR * high:
        return
    if not cache.add(f"{FINGERPRINT}:{start:%Y%m%d%H}", 1, _TOLD_SECONDS):
        return
    parts = sorted(reasons.items(), key=lambda item: (-item[1], item[0]))
    with sentry_sdk.new_scope() as scope:
        scope.fingerprint = [FINGERPRINT, start.isoformat()]
        logger.error(
            "The MCP server's exchange fails far more often than usual: %d failures "
            "in the hour from %s UTC, %s (%s).",
            total,
            start.strftime("%Y-%m-%d %H:%M"),
            "with no usual range yet"
            if usual is None
            else f"usually up to {high:,.0f}",
            ", ".join(f"{reason} {count}" for reason, count in parts),
        )
