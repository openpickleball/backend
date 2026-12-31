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
the claims, written through ``config.counters``. Whoever makes a claim 1 sends
the alert. When Valkey does not answer, nobody does: after an outage an alert may
be missing, but it never comes twice. Each key ends at a time that its period
alone decides, so it does not show when the last email went (OD32).
"""

import contextlib
import logging
import re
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
# The fields of a hash. They are stored, so a renamed one starts again.
SENT: Final = "sent"
WARNED: Final = "warned"
REACHED: Final = "reached"
REFUSED: Final = "refused"
# How long a hash stays, from the start of its period.
MONTH_KEPT: Final = timedelta(days=45)
DAY_KEPT: Final = timedelta(days=3)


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
        _tell_refusal(limit, today)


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
    warned, reached = _claim_month(today, reached=used >= limit)
    numbers: dict[str, int | str] = {"used": used, "limit": limit, "source": source}
    if warned:
        logger.warning(
            "Email limit: %s of %s monthly sends used (%s).", used, limit, source
        )
        limit_alerts.send(
            LimitAlert.MONTHLY_WARNING,
            period=month,
            message=f"Email: {used} of {limit} monthly sends used in {month} (UTC).",
            numbers=numbers,
        )
    if reached:
        logger.warning(
            "Email limit reached: %s of %s monthly sends used (%s).",
            used,
            limit,
            source,
        )
        limit_alerts.send(
            LimitAlert.MONTHLY_REACHED,
            period=month,
            message=(
                f"Email: the monthly limit is reached, with {used} of {limit} sends "
                f"used in {month} (UTC). OPEN still tries to send every email, but "
                "the provider may refuse it."
            ),
            numbers=numbers,
        )


def _tell_refusal(limit: Limit, today: date) -> None:
    if _add(_day_key(today), [REFUSED], _ends(today, DAY_KEPT)) != [1]:
        return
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


def _add(key: str, fields: list[str], ends: int) -> list[int] | None:
    """Add one to each of ``fields``, and return what they are now. None when
    Valkey did not answer."""
    commands: list[Command] = [("HINCRBY", key, field, 1) for field in fields]
    replies = counters.write([*commands, ("EXPIREAT", key, ends)])
    return None if replies is None else replies[: len(fields)]


def _add_to_month(day: date, fields: list[str]) -> list[int] | None:
    return _add(_month_key(day), fields, _ends(day.replace(day=1), MONTH_KEPT))


def _count_accepted(day: date) -> int | None:
    replies = _add_to_month(day, [SENT])
    return None if replies is None else replies[0]


def _claim_month(day: date, *, reached: bool) -> tuple[bool, bool]:
    """Whether this process is the one that sends the month's warning, and the
    alert that the budget is reached."""
    replies = _add_to_month(day, [WARNED, REACHED] if reached else [WARNED]) or [0]
    return replies[0] == 1, reached and replies[-1] == 1
