"""One Sentry event when an email limit is near or used up (#955).

This is the only place that sends one. ``apps.emails.budget`` calls it for the
day and ``apps.emails.provider_limits`` for the month and for a refusal. Each of
them first makes sure that nobody else sent the same alert.

An event holds counts, limits, the period, and the kind only. It is not a log
record: that would bring the running request or task along. So it is sent from
scopes of its own, without breadcrumbs, a request, a task, or a stack trace (ADR
0009). Its tag ``limit_alert`` is what an alert rule in Sentry looks for, and its
fingerprint makes a new issue for each new day or month, and for each new limit of
a month.

No name of a tag, a context, or a number may hold "email", "key", or another
word that ``config/sentry.py`` filters.
"""

import logging
from collections.abc import Mapping
from enum import StrEnum
from typing import Final

import sentry_sdk
from celery.exceptions import SoftTimeLimitExceeded
from sentry_sdk.scope import Scope, ScopeType, use_isolation_scope, use_scope

logger = logging.getLogger(__name__)

TAG: Final = "limit_alert"
CONTEXT: Final = "mail_limit"


class LimitAlert(StrEnum):
    """What an event is about. ``docs/runbook.md`` says what to do for each."""

    DAILY_WARNING = "daily-warning"
    DAILY_REACHED = "daily-reached"
    MONTHLY_WARNING = "monthly-warning"
    MONTHLY_REACHED = "monthly-reached"
    REFUSED_DAILY = "refused-daily"
    REFUSED_MONTHLY = "refused-monthly"


_REFUSALS: Final = frozenset({LimitAlert.REFUSED_DAILY, LimitAlert.REFUSED_MONTHLY})
_MONTHLY: Final = frozenset({LimitAlert.MONTHLY_WARNING, LimitAlert.MONTHLY_REACHED})


def send(
    kind: LimitAlert, *, period: str, message: str, numbers: Mapping[str, int | str]
) -> None:
    """Send one event about ``period``, a UTC day or month.

    Without Sentry it does nothing. It raises only a soft time limit, because
    its caller knows what is still to do. Any other failure is logged by class.
    """
    # Both limits can refuse emails on one day, and that is one problem.
    group = "refused" if kind in _REFUSALS else kind.value
    fingerprint = ["email-limit", group, period]
    if kind in _MONTHLY:
        # A budget that is raised in mid-month has alerts of its own.
        fingerprint.append(str(numbers["limit"]))
    try:
        with (
            use_isolation_scope(Scope(ty=ScopeType.ISOLATION)),
            use_scope(Scope(ty=ScopeType.CURRENT)),
        ):
            sentry_sdk.capture_event(
                {
                    "level": "error",
                    "message": message,
                    "tags": {TAG: kind.value},
                    "contexts": {CONTEXT: {**numbers, "period": period}},
                    "fingerprint": fingerprint,
                    # Without this, sentry-sdk adds the stack trace of the
                    # caller, which names the view or the task.
                    "threads": {"values": []},
                }
            )
    except SoftTimeLimitExceeded:
        raise
    except Exception as exc:  # An alert must never change what happens to an email.
        logger.warning("An email limit alert was not sent (%s).", type(exc).__name__)
