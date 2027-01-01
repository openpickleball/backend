"""An error when failed token exchanges jump (issue #945, ADR 0189).

Only OPEN's own MCP server may call ``/oauth/exchange/``. Many failures with
its secret mean that it has a defect, that somebody sends it junk, or that
somebody else has the secret. Many calls without the secret mean that the
server has an old one, or that a stranger calls. Anybody can send those, so
each of the two kinds has its own count, usual range, and alert.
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
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Final

import sentry_sdk
from django.core.cache import cache

from config import security_counts
from config.security_counts import Kind

logger = logging.getLogger(__name__)

_HOUR: Final = timedelta(hours=1)
# Longer than an hour is read.
_TOLD_SECONDS: Final = 3 * 3600


@dataclass(frozen=True, slots=True)
class _Alert:
    """What is said of one kind. The two never share a count or an alert."""

    kind: Kind
    fingerprint: str
    # Takes the count, the hour, and what is usual.
    message: str


_ALERTS: Final = (
    _Alert(
        Kind.TOKEN_EXCHANGES,
        "token-exchange-failures",
        "The MCP server's exchange fails far more often than usual: %d failures in "
        "the hour from %s UTC, %s",
    ),
    _Alert(
        Kind.EXCHANGE_CALLERS,
        "token-exchange-callers",
        "Calls to the MCP server's exchange without its secret are far more "
        "frequent than usual: %d in the hour from %s UTC, %s",
    ),
)


def check_failed_exchanges(now: datetime) -> None:
    """Log one error for each kind and hour with a jump: the running hour, and
    the one before, whose end no earlier check saw."""
    hour = now.astimezone(UTC).replace(minute=0, second=0, microsecond=0)
    for start in (hour - _HOUR, hour):
        counts = security_counts.read_hour(start.timestamp())
        for alert in _ALERTS:
            _check(alert, counts, start, now)


def _check(
    alert: _Alert, counts: dict[str, int], start: datetime, now: datetime
) -> None:
    # apps.operations reads this app's models, so import it only when needed.
    from apps.operations import services
    from apps.operations.collectors import SECURITY_TOTALS
    from apps.operations.thresholds import SECURITY_SPIKE_FACTOR, SECURITY_SPIKE_LEAST

    reasons = {
        reason: counts.get(f"{alert.kind}:{reason}", 0)
        for reason in security_counts.REASONS[alert.kind]
    }
    total = sum(reasons.values()) if reasons else counts.get(alert.kind, 0)
    if total < SECURITY_SPIKE_LEAST:
        return
    metric = SECURITY_TOTALS[alert.kind].name
    usual = services.read_usual([metric], now).get((metric, start.hour))
    if usual is not None and total <= SECURITY_SPIKE_FACTOR * usual[1]:
        return
    if not cache.add(f"{alert.fingerprint}:{start:%Y%m%d%H}", 1, _TOLD_SECONDS):
        return
    usually = (
        "with no usual range yet" if usual is None else f"usually up to {usual[1]:,.0f}"
    )
    parts = ", ".join(
        f"{reason} {count}"
        for reason, count in sorted(reasons.items(), key=lambda one: (-one[1], one[0]))
        if count
    )
    with sentry_sdk.new_scope() as scope:
        scope.fingerprint = [alert.fingerprint, start.isoformat()]
        logger.error(
            alert.message,
            total,
            start.strftime("%Y-%m-%d %H:%M"),
            f"{usually} ({parts})." if parts else f"{usually}.",
        )
