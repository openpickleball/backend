"""The daily email send budget (#37, ADR 0127).

The provider's free plan caps how many emails go out each day (decision
Q13 in #1). OPEN counts every email it queues in one cache key per UTC
day, with ``cache.incr`` (an atomic INCR on Valkey, so every worker and
web process shares the count). ``queue_email`` counts each email once its
transaction commits (``count_send``), and never waits: account,
security, and every other email that is not a match notice digest or a
rating change email always goes out.

Match notices wait in a per-Account digest (``apps.matches.digest``).
Before it sends a digest, the digest task reserves a send
(``reserve_digest_send``), which it gets only while the day's count stays
at or below ``EMAIL_DAILY_BUDGET`` less ``EMAIL_DIGEST_RESERVE``. Once the
count reaches that, they wait for the next UTC day, and the reserve is
left for the emails that never wait. The daily rating change email
(``apps.ratings.notices``, #58, ADR 0145) reserves its sends the same way,
late in the UTC day, so it uses what the digests left.

A warning is logged once a day when the count first reaches
``EMAIL_BUDGET_WARNING_PERCENT`` of the budget, and once when it reaches
the budget. Log lines hold counts and error classes only. Each of the two also
sends one Sentry event (``apps.emails.limit_alerts``, #955).

A cache error never stops an email: ``count_send`` logs it by class and
returns None. ``reserve_digest_send`` raises ``BudgetUnavailable`` on a
cache error, so a digest or a rating change email waits rather than goes
out uncounted; neither task logs that as a budget deferral.
"""

import logging
import math
from datetime import UTC, date
from typing import Final, Literal

from django.conf import settings
from django.core.cache import cache
from django.utils import timezone
from redis.exceptions import RedisError

from apps.emails import limit_alerts
from apps.emails.limit_alerts import LimitAlert

logger = logging.getLogger(__name__)

# Two days, so a key outlives its UTC day wherever the clock is read.
COUNTER_TTL_SECONDS = 2 * 24 * 60 * 60

# What a cache call can raise: Valkey's errors, a socket error, and the
# ValueError Django raises when incr finds the key gone (it expired
# between the add and the incr).
_CACHE_ERRORS = (RedisError, OSError, ValueError)

# What can wait for another day: the once-a-day flag and the name in the log.
_DEFERRED: Final = {
    "digests": ("deferred", "Email digests"),
    "rating_changes": ("deferred-rating-changes", "Rating change emails"),
}


def _today() -> date:
    """Today's date in UTC: the day a send counts toward."""
    return timezone.now().astimezone(UTC).date()


def counter_key(day: date) -> str:
    """The cache key that counts the emails queued on the UTC ``day``."""
    return f"email-budget:{day.isoformat()}"


def _flag_key(name: str, day: date) -> str:
    return f"email-budget-{name}:{day.isoformat()}"


def _incr(day: date) -> int:
    """Add one to the day's count and return it. Raises a cache error."""
    key = counter_key(day)
    cache.add(key, 0, COUNTER_TTL_SECONDS)
    return int(cache.incr(key))


def warning_from() -> int:
    """The day's count from which the budget has a warning, in the log and on
    the Operations dashboard (#811)."""
    return warning_share(settings.EMAIL_DAILY_BUDGET)


def warning_share(limit: int) -> int:
    """The count from which any ``limit`` of emails has a warning."""
    return math.ceil(limit * settings.EMAIL_BUDGET_WARNING_PERCENT / 100)


def digest_share() -> int:
    """The day's count from which digests and rating change emails wait."""
    share: int = settings.EMAIL_DAILY_BUDGET - settings.EMAIL_DIGEST_RESERVE
    return share


class BudgetUnavailable(Exception):
    """The send budget could not be read or changed (a cache error). The
    digest or rating change email waits; this is not a budget deferral."""


def count_send() -> int | None:
    """Count one email toward today's budget and return the day's count.

    Never raises: a cache error is logged by class and gives None, and the
    email goes out anyway. A failed warning never fails the count.
    """
    day = _today()
    try:
        value = _incr(day)
    except _CACHE_ERRORS as exc:
        logger.warning("Could not count an email send (%s).", type(exc).__name__)
        return None
    _warn(value, day)
    return value


def reserve_digest_send() -> date | None:
    """Reserve one send for a digest or a rating change email and return
    the UTC day it counts on, to give back with ``release_digest_send``.
    None when the day's digest share is used; the email then waits for the
    next day.

    The share is ``EMAIL_DAILY_BUDGET`` less ``EMAIL_DIGEST_RESERVE``. A
    refused reservation is given back at once, so the count holds only
    sends. Raises ``BudgetUnavailable`` on a cache error, after giving back
    a count it already made, so a digest never goes out uncounted. A failed
    warning never refuses a reservation.
    """
    day = _today()
    limit = digest_share()
    key = counter_key(day)
    counted = False
    try:
        cache.add(key, 0, COUNTER_TTL_SECONDS)
        counted = True
        value = int(cache.incr(key))
    except _CACHE_ERRORS as exc:
        logger.warning("Could not reserve a digest send (%s).", type(exc).__name__)
        if counted:
            # The incr may have counted before the error: give it back, so
            # the count never holds a send that did not happen.
            _give_back(day)
        raise BudgetUnavailable from None
    if value > limit:
        _give_back(day)
        return None
    _warn(value, day)
    return day


def _give_back(day: date) -> None:
    try:
        cache.decr(counter_key(day))
    except _CACHE_ERRORS as exc:
        logger.warning("Could not release a digest send (%s).", type(exc).__name__)


def release_digest_send(day: date) -> None:
    """Give back a reservation whose digest was not queued, on the day it
    was reserved (``reserve_digest_send``'s value), so a reservation made
    before midnight UTC and released after it leaves the new day alone.
    Never raises."""
    _give_back(day)


def count_today() -> int:
    """Today's count, for the Operations dashboard (#811). Raises on a cache
    error, so a count that is not known is never shown as zero."""
    return int(cache.get(counter_key(_today())) or 0)


def used_today() -> int | None:
    """Today's count, or None when nothing was counted or on a cache error."""
    try:
        value = cache.get(counter_key(_today()))
    except _CACHE_ERRORS:
        return None
    return None if value is None else int(value)


def note_deferred(
    waiting_accounts: int, *, kind: Literal["digests", "rating_changes"] = "digests"
) -> None:
    """Log, once a UTC day for each ``kind``, that these emails wait for
    another day. Counts only. Never raises."""
    flag, label = _DEFERRED[kind]
    day = _today()
    try:
        if not cache.add(_flag_key(flag, day), 1, COUNTER_TTL_SECONDS):
            return
    except _CACHE_ERRORS as exc:
        logger.warning(
            "Could not note deferred %s (%s).", label.lower(), type(exc).__name__
        )
        return
    logger.warning(
        "%s deferred: %s accounts waiting, %s of %s daily sends used.",
        label,
        waiting_accounts,
        used_today(),
        settings.EMAIL_DAILY_BUDGET,
    )


def _warn(value: int, day: date) -> None:
    """Log each warning the count ``value`` passed, and send its alert, once a
    UTC day. A cache error or a failed alert is logged by class. Only a soft
    time limit passes through."""
    try:
        _warn_once(value, day)
    except _CACHE_ERRORS as exc:
        logger.warning(
            "Could not check the email budget warnings (%s).", type(exc).__name__
        )


def _warn_once(value: int, day: date) -> None:
    total = settings.EMAIL_DAILY_BUDGET
    if value >= warning_from() and cache.add(
        _flag_key("warned", day), 1, COUNTER_TTL_SECONDS
    ):
        logger.warning("Email budget: %s of %s daily sends used.", value, total)
        limit_alerts.send(
            LimitAlert.DAILY_WARNING,
            period=day.isoformat(),
            message=f"Email: {value} of {total} daily sends used on {day} (UTC).",
            numbers={"used": value, "limit": total, "source": "open"},
        )
    if value >= total and cache.add(_flag_key("reached", day), 1, COUNTER_TTL_SECONDS):
        logger.warning(
            "Email budget reached: %s of %s daily sends used; digests wait for "
            "the next day.",
            value,
            total,
        )
        limit_alerts.send(
            LimitAlert.DAILY_REACHED,
            period=day.isoformat(),
            message=(
                f"Email: the daily limit is reached, with {value} of {total} sends "
                f"used on {day} (UTC). Match notice digests and rating change "
                "emails wait for the next day. OPEN still tries to send every "
                "other email."
            ),
            numbers={"used": value, "limit": total, "source": "open"},
        )
