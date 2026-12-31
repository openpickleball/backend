"""What the Delivery tab shows (#811, ADR 0165: OD3, OD4, OD8, OD26, OD32).

Whether emails and webhook events are late comes from the functions behind the
public status, and the emails that wait from the outbox itself. Everything else
comes from the stored samples of ``config/delivery_counts.py`` and
``delivery_records.py``, so no delivery is counted while a page opens.

These are totals of OPEN. Nothing here names a recipient, a partner application,
or an endpoint. The emails by group need ``accounts.view_user``, because the
account emails follow the sign-ups. How many endpoints are on needs the
permission of their total, and so does how many OPEN turned off. A read of these is made only for who may see it.
"""

from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from functools import partial
from typing import Any, Final

from django.conf import settings
from django.urls import reverse

from apps.charts.components import ChartSeries, Meter, Status, Threshold
from apps.emails import budget
from apps.emails.status import email_status
from apps.operations import registry, services
from apps.operations.activity import _days_of, _length, _period
from apps.operations.collectors import (
    EMAIL_SEND_WAITS,
    EMAILS_BY_GROUP,
    EMAILS_COUNTED_TODAY,
    EMAILS_ENDED,
    EMAILS_WAITING,
    OLDEST_DUE_WEBHOOK_EVENT,
    OLDEST_EMAIL_AGE,
    OLDEST_WEBHOOK_WAIT,
    PUSHES_ENDED,
    VIEW_ACCOUNTS,
    WEBHOOK_ENDPOINTS_IN_TROUBLE,
    WEBHOOK_ENDPOINTS_ON,
    WEBHOOK_ENDPOINTS_TURNED_OFF,
    WEBHOOK_EVENTS_LOST,
    WEBHOOK_EVENTS_WAITING,
    WEBHOOK_RETRIES,
    WEBHOOK_TRIES,
    WEBHOOK_TRY_TIMES,
)
from apps.operations.dashboard import (
    Drawn,
    Fact,
    Finding,
    HistoryChart,
    Link,
    Runbook,
    Section,
    Unavailable,
    View,
    known,
    time_text,
)
from apps.operations.match_health import _added, _bars, _named, _percentiles
from apps.operations.registry import ALL_STAFF, Metric, Unit
from apps.operations.services import Series, TimeRange
from apps.operations.thresholds import (
    DAILY_TOTAL_KNOWN_FOR,
    QUEUE_WAITING_KNOWN_FOR,
    email_delay,
    webhook_delay,
)
from apps.webhooks.status import webhook_status
from config import operations, response_times
from config.delivery_counts import EmailEnd, EmailGroup, PushEnd
from config.task_counters import WAIT_BOUNDS

_DAY: Final = timedelta(days=1)
VIEW_DELIVERIES: Final = "webhooks.view_webhookdelivery"

NOTE: Final = (
    "These are totals of all of OPEN. The Services tab has how the calls to the "
    "email and push services went. p50 and p95 are estimates from counts in ranges. "
    "Test events of a sandbox are not counted. OPEN never measures whether somebody "
    "opened an email or clicked a link in it."
)

# Now


def _outbox(view: View) -> operations.EmailOutbox:
    return view.need("email_outbox", operations.email_outbox)


def _emails_on_time(view: View) -> bool:
    return view.need("email_status", email_status) == "ok"


def _webhooks_on_time(view: View) -> bool:
    return view.need("webhook_status", webhook_status) == "ok"


def _on_time_text(on_time: bool) -> str:
    return "On time" if on_time else "Delayed"


def _counted_today(view: View) -> tuple[datetime, float] | None:
    """The newest count of the emails of this UTC day, and its hour. None when
    the day has none yet."""
    midnight = registry.floor(view.now, _DAY)
    found = view.need(
        "emails_counted_today",
        lambda: services.read_latest([EMAILS_COUNTED_TODAY.name], midnight),
    )
    return found.get((EMAILS_COUNTED_TODAY.name, ""))


def judge(view: View) -> Finding:
    """One that is late shows even when the other cannot be read.

    An endpoint that fails is never a problem here: its receiver is the
    partner's, and OPEN turns it off and tells them by itself.
    """
    emails = known(lambda: _emails_on_time(view))
    webhooks = known(lambda: _webhooks_on_time(view))
    if emails is False and webhooks is False:
        # Both at once: most likely the worker.
        return Finding(
            Status.PROBLEM,
            "Emails and webhook events are late.",
            Runbook.COMMON_CAUSES,
        )
    if emails is False:
        return Finding(Status.PROBLEM, "Emails are late.", Runbook.EMAILS_LATE)
    if webhooks is False:
        return Finding(
            Status.PROBLEM, "Webhook events are late.", Runbook.WEBHOOKS_LATE
        )
    # The status does not say when this one is not known. The section does.
    counted = known(lambda: _counted_today(view))
    if isinstance(counted, tuple) and counted[1] >= budget.warning_from():
        return Finding(
            Status.WARNING,
            f"{counted[1]:,.0f} of {settings.EMAIL_DAILY_BUDGET:,} emails of today's "
            "budget are used.",
            Runbook.EMAIL_BUDGET,
        )
    if isinstance(emails, Unavailable) or isinstance(webhooks, Unavailable):
        raise Unavailable
    return Finding(Status.OK, "Emails and webhook events are on time.")


def _webhooks_now(view: View) -> dict[tuple[str, str], tuple[datetime, float]]:
    """The newest hourly samples of webhooks, none from an older hour."""
    names = [
        metric.name
        for metric in (
            WEBHOOK_EVENTS_WAITING,
            OLDEST_DUE_WEBHOOK_EVENT,
            WEBHOOK_ENDPOINTS_IN_TROUBLE,
        )
    ]
    return view.need(
        "webhook_samples",
        lambda: services.read_latest(names, view.now - QUEUE_WAITING_KNOWN_FOR),
    )


def _events_waiting_text(view: View) -> str:
    found = _webhooks_now(view)
    try:
        # One run stores both.
        _, waiting = found[WEBHOOK_EVENTS_WAITING.name, ""]
        _, seconds = found[OLDEST_DUE_WEBHOOK_EVENT.name, ""]
    except KeyError:
        raise Unavailable from None
    if not waiting:
        return "None"
    if not seconds:
        return f"{waiting:,.0f}, each for a later try"
    return f"{waiting:,.0f}, the oldest due for {_length(seconds, view)}"


def _in_trouble_text(view: View) -> str:
    found = _webhooks_now(view)
    try:
        failing, resting = (
            found[WEBHOOK_ENDPOINTS_IN_TROUBLE.name, label][1]
            for label in ("failing", "resting")
        )
    except KeyError:
        raise Unavailable from None
    return f"{failing:,.0f} failing, {resting:,.0f} resting"


def _latest_day(title: str, metric: Metric) -> Fact:
    """The newest daily number. Each is a read of its own, so nobody waits for one
    that they may not see."""

    def read(view: View) -> str:
        since = (view.now.astimezone(UTC) - DAILY_TOTAL_KNOWN_FOR).date()
        found = view.need(
            f"latest_{metric.name}",
            lambda: services.read_latest_days([metric.name], since),
        )
        if (metric.name, "") not in found:
            raise Unavailable
        day, value = found[metric.name, ""]
        return f"{value:,.0f} on {day}"

    return Fact(title, metric.seen_by, read)


FACTS: Final = (
    Fact("Emails waiting", ALL_STAFF, lambda view: f"{_outbox(view).waiting:,}"),
    Fact(
        "Oldest email",
        ALL_STAFF,
        lambda view: time_text(_outbox(view).oldest, view, none="none"),
    ),
    Fact("Emails", ALL_STAFF, lambda view: _on_time_text(_emails_on_time(view))),
    Fact(
        "Webhook events",
        ALL_STAFF,
        lambda view: _on_time_text(_webhooks_on_time(view)),
    ),
    Fact("Webhook events waiting", ALL_STAFF, _events_waiting_text),
    Fact("Webhook endpoints", ALL_STAFF, _in_trouble_text),
    _latest_day("Webhook endpoints turned off by OPEN", WEBHOOK_ENDPOINTS_TURNED_OFF),
    _latest_day("Webhook endpoints that are on", WEBHOOK_ENDPOINTS_ON),
)


# The sections


def _budget_status(used: float) -> Status:
    if used >= settings.EMAIL_DAILY_BUDGET:
        return Status.PROBLEM
    return Status.WARNING if used >= budget.warning_from() else Status.OK


def _budget(view: View) -> dict[str, Any]:
    counted = _counted_today(view)
    context = {
        "meter": None,
        "waits_from": budget.digest_share(),
        "reserve": settings.EMAIL_DIGEST_RESERVE,
    }
    if counted is None:
        return context
    at, used = counted
    return {
        **context,
        "meter": Meter(
            id="emails-of-today",
            title="Emails of today",
            unit=Unit.COUNT,
            value=used,
            limit=settings.EMAIL_DAILY_BUDGET,
            status=_budget_status(used),
        ),
        "hour": f"{at.astimezone(UTC):%Y-%m-%d %H:%M} UTC",
    }


_GROUP_TITLES: Final[Mapping[str, str]] = {
    EmailGroup.ACCOUNT: "Accounts",
    EmailGroup.MATCH: "Matches and ratings",
    EmailGroup.ORGANIZER: "Organizers and Clubs",
    EmailGroup.OTHER: "Other",
}


def _groups(view: View) -> dict[str, Any]:
    name = EMAILS_BY_GROUP.name
    days = _days_of(view.time_range)
    found: dict[tuple[str, date], float] = view.need(
        "emails_by_group", lambda: services.read_days(name, days)
    )
    shown = services.shown_days(days, view.now)
    counted = {day for _, day in found}

    def total(group: str, end: str) -> str:
        label = f"{group}.{end}"
        return f"{sum(found.get((label, day), 0) for day in shown):,.0f}"

    return {
        "rows": [
            (title, *(total(group, end) for end in EmailEnd))
            for group, title in _GROUP_TITLES.items()
        ]
        if counted
        else [],
        "period": _period(shown),
        "missing": len(set(shown) - counted),
    }


# In the order of the table.
_RESULT_TITLES: Final[Mapping[str, str]] = {
    "delivered": "Delivered",
    "refused": "Refused (another answer, such as 3xx or 4xx)",
    "rate_limited": "Rate limited (429)",
    "server_error": "Server error (5xx)",
    "timeout": "No answer in time",
    "tls": "TLS error",
    "connection": "No connection",
    "protocol": "An answer that is not HTTP",
    "dns": "The name did not resolve",
    "blocked": "OPEN may not send to the URL",
    "interrupted": "The worker stopped before the end",
}


def _links(view: View) -> list[Link]:
    """The delivery list with one filter set. Never by application or endpoint."""
    if not view.may_see(VIEW_DELIVERIES):
        return []
    changelist = reverse("admin:webhooks_webhookdelivery_changelist")
    return [
        Link(title, f"{changelist}?{query}")
        for title, query in (
            ("Tries with another answer", "result=answer"),
            ("Tries without an answer", "result=no_answer"),
            ("Tries of failed events", "status=failed"),
            ("Tries of expired events", "status=expired"),
        )
    ]


def _tries(view: View) -> dict[str, Any]:
    names = [
        metric.name for metric in (WEBHOOK_TRIES, WEBHOOK_RETRIES, WEBHOOK_EVENTS_LOST)
    ]
    totals = view.need(
        "webhook_tries_totals", lambda: services.read_totals(names, view.time_range)
    )

    def count(metric: Metric, label: str = "") -> str:
        return f"{totals.get((metric.name, label), 0):,.0f}"

    # A collector can fail alone, so each part has only its own rows to judge by.
    stored = {name for name, _ in totals}
    return {
        "results": [
            (title, count(WEBHOOK_TRIES, label))
            for label, title in _RESULT_TITLES.items()
        ]
        if WEBHOOK_TRIES.name in stored
        else [],
        "retries": count(WEBHOOK_RETRIES),
        "lost": [
            (
                "OPEN gave up: refused for good, or the last try failed",
                count(WEBHOOK_EVENTS_LOST, "failed"),
            ),
            (
                f"Not sent within {settings.WEBHOOK_SEND_WINDOW_HOURS} hours",
                count(WEBHOOK_EVENTS_LOST, "expired"),
            ),
        ]
        if WEBHOOK_EVENTS_LOST.name in stored
        else [],
        "whole_days": view.time_range is TimeRange.YEAR,
        "links": _links(view),
    }


SECTIONS: Final = (
    Section("Email budget", ALL_STAFF, "admin/operations/email_budget.html", _budget),
    Section(
        "Emails by group",
        VIEW_ACCOUNTS,
        "admin/operations/email_groups.html",
        _groups,
        uses_range=True,
    ),
    Section(
        "Webhook tries",
        ALL_STAFF,
        "admin/operations/webhook_tries.html",
        _tries,
        uses_range=True,
    ),
)


# The charts

_END_TITLES: Final[Mapping[str, str]] = {
    EmailEnd.SENT: "Sent",
    EmailEnd.RETRIED: "Tried again",
    EmailEnd.FAILED: "Given up",
    PushEnd.EXPIRED: "Subscription expired",
}
# Each result of a try is in one part of each of the two charts, but a try that
# was delivered is no error. A chart holds six lines at most, and the table has
# every result.
_TRY_PARTS: Final[Mapping[str, tuple[str, ...]]] = {
    "Delivered": ("delivered",),
    "Refused or rate limited": ("refused", "rate_limited"),
    "Server error": ("server_error",),
    "No answer": (
        *("timeout", "tls", "connection", "protocol", "dns"),
        *("blocked", "interrupted"),
    ),
}
_ERROR_PARTS: Final[Mapping[str, tuple[str, ...]]] = {
    "Refused": ("refused",),
    "Rate limited": ("rate_limited",),
    "Server error": ("server_error",),
    "No answer in time": ("timeout",),
    "Connection, name, TLS, or protocol": ("connection", "dns", "tls", "protocol"),
    "Not sent, or stopped by OPEN": ("blocked", "interrupted"),
}


def _parts(
    parts: Mapping[str, tuple[str, ...]], found: Sequence[Series]
) -> list[ChartSeries]:
    """A line for each part, which adds up the series of its labels."""
    return [
        ChartSeries(title, _added([one for one in found if one.label in labels]))
        for title, labels in parts.items()
    ]


def _sent_by_group(found: Sequence[Series]) -> list[ChartSeries]:
    sent = {f"{group}.{EmailEnd.SENT}": title for group, title in _GROUP_TITLES.items()}
    return _named(sent, [one for one in found if one.label in sent])


def _times(
    id: str,
    title: str,
    metric: Metric,
    bounds: Sequence[int],
    threshold: Callable[[], Threshold] | None = None,
) -> HistoryChart:
    work_out = partial(response_times.percentile, bounds=bounds)
    return HistoryChart(
        id,
        title,
        metric.name,
        "Time",
        drawn=Drawn(Unit.SECONDS, partial(_percentiles, work_out)),
        threshold=threshold,
    )


def _late_email() -> Threshold:
    return Threshold(email_delay().total_seconds(), "Late")


CHARTS: Final = (
    HistoryChart(
        "emails-waiting",
        "Emails waiting",
        EMAILS_WAITING.name,
        "Emails",
        series_label="Emails",
    ),
    HistoryChart(
        "oldest-email-age",
        "Age of the oldest waiting email",
        OLDEST_EMAIL_AGE.name,
        "Age",
        series_label="Oldest email",
        threshold=_late_email,
    ),
    _bars(
        "emails-ended",
        "Emails by what became of them",
        EMAILS_ENDED,
        "Emails",
        partial(_named, _END_TITLES),
    ),
    _bars(
        "emails-sent-by-group",
        "Emails sent each day by group",
        EMAILS_BY_GROUP,
        "Emails",
        _sent_by_group,
    ),
    _times(
        "email-send-waits",
        "Time from queued to sent for emails",
        EMAIL_SEND_WAITS,
        WAIT_BOUNDS,
        _late_email,
    ),
    HistoryChart(
        "emails-counted-today",
        "Emails counted toward the budget of the day",
        EMAILS_COUNTED_TODAY.name,
        "Emails",
        series_label="Emails so far",
        threshold=lambda: Threshold(settings.EMAIL_DAILY_BUDGET, "Budget"),
    ),
    _bars(
        "pushes-ended",
        "Pushes by what became of them",
        PUSHES_ENDED,
        "Pushes",
        partial(_named, _END_TITLES),
    ),
    _bars(
        "webhook-tries-by-result",
        "Webhook tries by result",
        WEBHOOK_TRIES,
        "Tries",
        partial(_parts, _TRY_PARTS),
    ),
    _bars(
        "webhook-errors",
        "Webhook errors by kind",
        WEBHOOK_TRIES,
        "Tries",
        partial(_parts, _ERROR_PARTS),
    ),
    _times(
        "webhook-response-times",
        "Response time of webhook receivers",
        WEBHOOK_TRY_TIMES,
        response_times.BOUNDS,
    ),
    HistoryChart(
        "webhook-events-waiting",
        "Webhook events waiting",
        WEBHOOK_EVENTS_WAITING.name,
        "Events",
        series_label="Events",
    ),
    HistoryChart(
        "oldest-due-webhook-event",
        "Time since the oldest due webhook event was due",
        OLDEST_DUE_WEBHOOK_EVENT.name,
        "Time",
        series_label="Oldest due event",
    ),
    HistoryChart(
        "oldest-webhook-wait",
        "Longest time a due webhook event went without a try at its endpoint or a "
        "rest of it",
        OLDEST_WEBHOOK_WAIT.name,
        "Time",
        series_label="Longest time without a try",
        threshold=lambda: Threshold(webhook_delay().total_seconds(), "Late"),
    ),
    _bars(
        "webhook-events-lost",
        "Webhook events that OPEN stopped sending",
        WEBHOOK_EVENTS_LOST,
        "Events",
        partial(_named, {"failed": "OPEN gave up", "expired": "Too old"}),
    ),
    HistoryChart(
        "webhook-endpoints-in-trouble",
        "Webhook endpoints that rest or fail",
        WEBHOOK_ENDPOINTS_IN_TROUBLE.name,
        "Endpoints",
        drawn=Drawn(
            Unit.COUNT,
            partial(_named, {"resting": "Resting", "failing": "Failing"}),
        ),
    ),
    HistoryChart(
        "webhook-endpoints-turned-off",
        "Webhook endpoints turned off by OPEN",
        WEBHOOK_ENDPOINTS_TURNED_OFF.name,
        "Endpoints",
        series_label="Turned off",
    ),
)
