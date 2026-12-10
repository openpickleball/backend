"""The daily email send budget (#37, ADR 0127).

The provider's free plan caps how many emails go out each day (decision
Q13 in #1). OPEN counts every email it queues in one cache key per UTC
day, with ``cache.incr`` (an atomic INCR on Valkey, so every worker and
web process shares the count). ``queue_email`` counts each email once its
transaction commits (``count_send``), and never waits: account,
security, and every other email that is not a match notice digest always
goes out.

Match notices wait in a per-Account digest (``apps.matches.digest``).
Before it sends a digest, the digest task reserves a send
(``reserve_digest_send``), which it gets only while the day's count stays
at or below ``EMAIL_DAILY_BUDGET`` less ``EMAIL_DIGEST_RESERVE``. Once the
count reaches that, digests wait for the next UTC day, and the reserve is
left for the emails that never wait.

A warning is logged once a day when the count first reaches
``EMAIL_BUDGET_WARNING_PERCENT`` of the budget, and once when it reaches
the budget. Log lines hold counts and error classes only.

A cache error never stops an email: ``count_send`` logs it by class and
returns None. ``reserve_digest_send`` refuses on a cache error, so a
digest waits rather than goes out uncounted.
"""

import logging
import math
from datetime import UTC, date

from django.conf import settings
from django.core.cache import cache
from django.utils import timezone
from redis.exceptions import RedisError

logger = logging.getLogger(__name__)

# Two days, so a key outlives its UTC day wherever the clock is read.
COUNTER_TTL_SECONDS = 2 * 24 * 60 * 60

# What a cache call can raise: Valkey's errors, a socket error, and the
# ValueError Django raises when incr finds the key gone (it expired
# between the add and the incr).
_CACHE_ERRORS = (RedisError, OSError, ValueError)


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


def count_send() -> int | None:
    """Count one email toward today's budget and return the day's count.

    Never raises: a cache error is logged by class and gives None, and the
    email goes out anyway.
    """
    day = _today()
    try:
        value = _incr(day)
        _warn(value, day)
    except _CACHE_ERRORS as exc:
        logger.warning("Could not count an email send (%s).", type(exc).__name__)
        return None
    return value


def reserve_digest_send() -> bool:
    """Reserve one send for a digest. False when the day's digest share is
    used, or on a cache error; the digest then waits.

    The share is ``EMAIL_DAILY_BUDGET`` less ``EMAIL_DIGEST_RESERVE``. A
    refused reservation is given back at once, so the count holds only
    sends.
    """
    day = _today()
    limit = settings.EMAIL_DAILY_BUDGET - settings.EMAIL_DIGEST_RESERVE
    try:
        value = _incr(day)
        if value > limit:
            cache.decr(counter_key(day))
            return False
        _warn(value, day)
    except _CACHE_ERRORS as exc:
        logger.warning("Could not reserve a digest send (%s).", type(exc).__name__)
        return False
    return True


def release_digest_send() -> None:
    """Give back a reservation whose digest was not queued. Never raises."""
    try:
        cache.decr(counter_key(_today()))
    except _CACHE_ERRORS as exc:
        logger.warning("Could not release a digest send (%s).", type(exc).__name__)


def used_today() -> int | None:
    """Today's count, or None when nothing was counted or on a cache error."""
    try:
        value = cache.get(counter_key(_today()))
    except _CACHE_ERRORS:
        return None
    return None if value is None else int(value)


def note_deferred(waiting_accounts: int) -> None:
    """Log, once a UTC day, that digests wait for the next day. Counts
    only. Never raises."""
    day = _today()
    try:
        if not cache.add(_flag_key("deferred", day), 1, COUNTER_TTL_SECONDS):
            return
    except _CACHE_ERRORS as exc:
        logger.warning("Could not note deferred digests (%s).", type(exc).__name__)
        return
    logger.warning(
        "Email digests deferred: %s accounts waiting, %s of %s daily sends used.",
        waiting_accounts,
        used_today(),
        settings.EMAIL_DAILY_BUDGET,
    )


def _warn(value: int, day: date) -> None:
    """Log each warning the count ``value`` passed, once a UTC day."""
    total = settings.EMAIL_DAILY_BUDGET
    threshold = math.ceil(total * settings.EMAIL_BUDGET_WARNING_PERCENT / 100)
    if value >= threshold and cache.add(
        _flag_key("warned", day), 1, COUNTER_TTL_SECONDS
    ):
        logger.warning("Email budget: %s of %s daily sends used.", value, total)
    if value >= total and cache.add(_flag_key("reached", day), 1, COUNTER_TTL_SECONDS):
        logger.warning(
            "Email budget reached: %s of %s daily sends used; digests wait for "
            "the next day.",
            value,
            total,
        )
