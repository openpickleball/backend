"""The month's email limit, and the emails refused for a limit (#955).

The send task calls ``note_send`` last, once the database says what became of
the email. So nothing that goes wrong here can stop, delay, or repeat one.

**The month.** The provider's answer has a header with the emails that it counts
this month. Its form is not documented, so only a plain number is read. Without
one, OPEN's own count of the emails that the provider accepted in the UTC month
stands in for it. That count leaves out what was sent outside OPEN. An alert goes
out at ``EMAIL_BUDGET_WARNING_PERCENT`` of ``EMAIL_MONTHLY_BUDGET`` and at the
budget.

**A refusal.** The provider answers 429 with a code that names the daily or the
monthly limit. One alert a UTC day covers both.

**Once.** A hash in Valkey for each month and one for each day hold the count and
the claims, written through ``config.counters``. A claim holds a random name of
the process that made it first, and only that process sends the alert. It
remembers what it has told, so it tells once. Valkey can make a claim and lose
its answer. Then nothing is known and nobody tells, but the next try of the same
process finds its own name. An alert may be missing, when Valkey does not answer
or when the process that holds a claim ends before it tells, but it never comes
twice. Each key ends at a time that its period alone decides, so it does not show
when the last email went (OD32).
"""

import contextlib
import logging
import os
import re
import secrets
import threading
from collections import deque
from collections.abc import Iterator
from datetime import UTC, date, datetime, time, timedelta
from typing import Final, Literal

import requests
from anymail.exceptions import AnymailAPIError
from celery.exceptions import SoftTimeLimitExceeded
from django.conf import settings
from django.core.mail import EmailMessage

from apps.emails import budget, limit_alerts
from apps.emails.limit_alerts import LimitAlert
from config import counters
from config.counters import Command

logger = logging.getLogger(__name__)

type Limit = Literal["daily", "monthly"]

MONTHLY_HEADER: Final = "x-resend-monthly-quota"
# The fields of a hash. They are stored, so a renamed one starts again. The
# month's two claims also have the limit in their name, such as "warned:3000".
SENT: Final = "sent"
WARNED: Final = "warned"
REACHED: Final = "reached"
REFUSED: Final = "refused"
# How long a hash stays, from the start of its period.
MONTH_KEPT: Final = timedelta(days=45)
DAY_KEPT: Final = timedelta(days=3)
# More than one process can claim while its periods last.
TOLD_KEPT: Final = 100


def refused_limit(failure: Exception | None) -> Limit | None:
    """The limit that the provider refused an email for, or None.

    It never raises, a soft time limit included: the task has not released or
    deleted the email's row yet.
    """
    if not isinstance(failure, AnymailAPIError):
        return None
    response = _response_of(failure)
    if response is None or response.status_code != 429:
        return None
    try:
        body = response.json()
    except Exception:  # The body can hold anything. It is no answer that we know.
        return None
    match body:
        case {"name": "daily_quota_exceeded"}:
            return "daily"
        case {"name": "monthly_quota_exceeded"}:
            return "monthly"
    return None


def monthly_used(response: requests.Response) -> int | None:
    """The provider's own count of this month's emails, when it is readable."""
    value = response.headers.get(MONTHLY_HEADER)
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,9}", value.strip()):
        return None
    return int(value)


def note_send(message: EmailMessage | None, failure: Exception | None) -> None:
    """Count an accepted email, and send each alert that is due.

    ``message`` is what was sent, and ``failure`` the error, if there was one. It
    never raises, and drops a soft time limit: a retry is all that its caller
    still has to do, and without it the email would wait for the sweep.
    """
    with contextlib.suppress(SoftTimeLimitExceeded):
        try:
            _note(message, failure)
        except SoftTimeLimitExceeded:
            raise
        except Exception as exc:  # An alert must never change the work.
            logger.warning(
                "The email limits were not checked (%s).", type(exc).__name__
            )


def _note(message: EmailMessage | None, failure: Exception | None) -> None:
    today = budget._today()
    response = _response_of(
        getattr(message, "anymail_status", None) if failure is None else failure
    )
    used = None if response is None else monthly_used(response)
    source = "open" if used is None else "provider"
    if failure is None:
        counted = _count_accepted(today)
        used = counted if used is None else used
    if used is not None:
        _judge_month(used, source, today)
    if limit := refused_limit(failure):
        _judge_refusal(limit, today)


def _response_of(holder: object) -> requests.Response | None:
    """The provider's answer, from an error or from anymail's status of a
    message. Another email backend has none."""
    for name in ("response", "esp_response"):
        found = getattr(holder, name, None)
        # Not by its truth: a response with an error status is false.
        if isinstance(found, requests.Response):
            return found
    return None


def _judge_month(used: int, source: str, today: date) -> None:
    limit = settings.EMAIL_MONTHLY_BUDGET
    if used < budget.warning_share(limit):
        return
    month = _month(today)
    numbers: dict[str, int | str] = {"used": used, "limit": limit, "source": source}
    # A claim is for one limit, so a budget that is raised in mid-month alerts
    # again when the month nears the new one.
    warned, reached = f"{WARNED}:{limit}", f"{REACHED}:{limit}"
    due = [warned, reached] if used >= limit else [warned]
    for claim in _claimed(_month_key(today), due, _month_ends(today)):
        _tell_month(claim == reached, month, numbers)


def _tell_month(reached: bool, month: str, numbers: dict[str, int | str]) -> None:
    used, limit, source = numbers["used"], numbers["limit"], numbers["source"]
    logger.warning(
        "Email limit%s: %s of %s monthly sends used (%s).",
        " reached" if reached else "",
        used,
        limit,
        source,
    )
    if source == "provider":
        # Its month may start on another day, so the emails may be older.
        seen = (
            f"provider counts {used} of {limit} monthly sends (seen in {month}, UTC)."
        )
        message = f"Email: the {seen}"
        if reached:
            message = f"Email: the monthly limit is reached. The {seen}"
    elif reached:
        message = (
            f"Email: the monthly limit is reached, with {used} of {limit} sends "
            f"used in {month} (UTC)."
        )
    else:
        message = f"Email: {used} of {limit} monthly sends used in {month} (UTC)."
    if reached:
        message += (
            " OPEN still tries to send every email, but the provider may refuse it."
        )
    limit_alerts.send(
        LimitAlert.MONTHLY_REACHED if reached else LimitAlert.MONTHLY_WARNING,
        period=month,
        message=message,
        numbers=numbers,
    )


def _judge_refusal(limit: Limit, today: date) -> None:
    for _ in _claimed(_day_key(today), [REFUSED], _ends(today, DAY_KEPT)):
        _tell_refusal(limit, today)


def _tell_refusal(limit: Limit, today: date) -> None:
    if limit == "daily":
        kind, setting = LimitAlert.REFUSED_DAILY, settings.EMAIL_DAILY_BUDGET
    else:
        kind, setting = LimitAlert.REFUSED_MONTHLY, settings.EMAIL_MONTHLY_BUDGET
    logger.warning(
        "Email limit: the provider refused an email for its %s limit (setting: %s).",
        limit,
        setting,
    )
    limit_alerts.send(
        kind,
        period=today.isoformat(),
        message=(
            f"Email: the provider refused an email on {today} (UTC), because its "
            f"{limit} limit is used up. OPEN's setting for that limit is {setting}. "
            "OPEN tries each refused email for about 15 minutes and then drops it."
        ),
        numbers={"limit": setting},
    )


# Valkey


def _month(day: date) -> str:
    return f"{day:%Y-%m}"


def _month_key(day: date) -> str:
    return f"open-counters:email-limits:{_month(day)}"


def _day_key(day: date) -> str:
    return f"open-counters:email-limits:{day.isoformat()}"


def _ends(start: date, kept: timedelta) -> int:
    """When a hash ends: ``kept`` after midnight UTC of ``start``."""
    return int((datetime.combine(start, time(), UTC) + kept).timestamp())


def _month_ends(day: date) -> int:
    return _ends(day.replace(day=1), MONTH_KEPT)


def _count_accepted(day: date) -> int | None:
    """Count one email, and return the month's count. None when Valkey did not
    answer."""
    key = _month_key(day)
    replies = counters.write(
        [("HINCRBY", key, SENT, 1), ("EXPIREAT", key, _month_ends(day))]
    )
    return None if replies is None else replies[0]


class _Holder:
    """This process, as the holder of claims, and what it has told."""

    def __init__(self) -> None:
        self.name = secrets.token_hex(8)
        self._told: deque[tuple[str, str]] = deque(maxlen=TOLD_KEPT)
        self._lock = threading.Lock()

    def first_time(self, key: str, field: str) -> bool:
        with self._lock:
            if (key, field) in self._told:
                return False
            self._told.append((key, field))
            return True


_holder = _Holder()


def forget() -> None:
    """Be another holder that has told nothing: a forked child, or a test."""
    global _holder
    _holder = _Holder()


# The worker forks its children, and two of them must not hold one claim.
os.register_at_fork(after_in_child=forget)


def _claimed(key: str, fields: list[str], ends: int) -> Iterator[str]:
    """Claim ``fields``, and give each that this process holds and has not told.

    Each is marked as told when it is given, before the alert goes out. So a soft
    time limit during one alert leaves the next for a later email.
    """
    holder = _holder
    commands: list[Command] = []
    for field in fields:
        commands += [("HSETNX", key, field, holder.name), ("HGET", key, field)]
    replies = counters.write([*commands, ("EXPIREAT", key, ends)])
    if replies is None:
        return
    for field, name in zip(fields, replies[1::2], strict=True):
        if name == holder.name and holder.first_time(key, field):
            yield field
