"""What the database tells about webhooks (#811, ADR 0165).

``apps.operations.collectors`` stores the numbers, and the Delivery tab shows
them (``delivery_health.py``). OPEN keeps each webhook event and each try to send
one for 30 days, so nothing counts them as they are sent, and no send can be held
up by it.

Only counts leave the database. Never a URL, a secret, a body, an event's type,
an endpoint, or a partner application (OD3, OD4). The type stays out because the
number of match events would show the matches to somebody without
``matches.view_match``.

Webhook Test Events of a sandbox are in no number. The models load inside the
functions, because ``collectors.py`` reads the labels in every process. A test
compares the labels with the enums.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Final

from django.db.models import Count, Q

from apps.sandbox.checks import in_sandbox
from config import response_times

# What a try came to. "refused" is any other answer than 2xx, 429, and 5xx.
# "blocked" is a URL that OPEN may not send to, and "interrupted" a try whose
# worker stopped.
TRY_RESULTS: Final = (
    *("delivered", "refused", "rate_limited", "server_error"),
    *("timeout", "tls", "connection", "protocol", "dns", "blocked", "interrupted"),
)
# How an event is lost: OPEN gave up, or it was too old to send.
LOST: Final = ("failed", "expired")


@dataclass(frozen=True, slots=True)
class Tries:
    results: Mapping[str, int]
    # Those with an answer, by the range of the response time.
    times: Mapping[str, int]
    # Those that were not the first of their event.
    retries: int


@dataclass(frozen=True, slots=True)
class Endpoints:
    on: int
    # Of those that are on, each in one of these two at most.
    resting: int
    failing: int
    # Off, because OPEN turned it off.
    turned_off: int


def _within(field: str, start: datetime, end: datetime) -> Q:
    return Q(**{f"{field}__gte": start, f"{field}__lt": end})


def _results() -> dict[str, Q]:
    from apps.webhooks.models import DeliveryError

    status = "status_code"
    no_answer = Q(status_code__isnull=True)
    return {
        "delivered": _between(status, 200, 300),
        "refused": Q(status_code__lt=200)
        | _between(status, 300, 429)
        | _between(status, 430, 500),
        "rate_limited": Q(status_code=429),
        "server_error": Q(status_code__gte=500),
        "timeout": Q(error=DeliveryError.TIMEOUT),
        "tls": Q(error=DeliveryError.TLS),
        "connection": Q(error=DeliveryError.CONNECTION),
        "protocol": Q(error=DeliveryError.PROTOCOL),
        "dns": Q(error=DeliveryError.DNS),
        "blocked": Q(error=DeliveryError.REFUSED),
        # A try that still has no result will get none: it is stopped after 90
        # seconds, and an hour is read minutes after it ended.
        "interrupted": no_answer & Q(error__in=["", DeliveryError.INTERRUPTED]),
    }


def _between(field: str, low: int, high: int) -> Q:
    return Q(**{f"{field}__gte": low, f"{field}__lt": high})


def _times() -> dict[str, Q]:
    """The ranges of ``response_times``, as conditions on the time in
    milliseconds."""
    found: dict[str, Q] = {}
    longer = Q(status_code__isnull=False)
    for bound in response_times.BOUNDS:
        found[response_times.label_for(bound / 1000)] = longer & Q(
            duration_ms__lte=bound
        )
        longer = Q(status_code__isnull=False, duration_ms__gt=bound)
    return {**found, response_times.LABELS[-1]: longer}


def webhook_tries(start: datetime, end: datetime) -> Tries:
    """The tries that started from ``start`` until ``end``."""
    from apps.webhooks.models import WebhookDelivery

    # The check before sending may drop an event, and its tries stay. In a
    # sandbox nothing then tells whether it was a test.
    no_test = Q(webhook_event__is_test=False)
    if not in_sandbox():
        no_test |= Q(webhook_event__isnull=True)
    results, times = _results(), _times()
    counts = {f"result_{name}": is_so for name, is_so in results.items()}
    counts |= {f"time_{name}": is_so for name, is_so in times.items()}
    counts["retries"] = Q(attempt__gt=1)
    found = WebhookDelivery.objects.filter(
        no_test, _within("started_at", start, end)
    ).aggregate(**{name: Count("pk", filter=is_so) for name, is_so in counts.items()})
    return Tries(
        results={name: found[f"result_{name}"] for name in results},
        times={name: found[f"time_{name}"] for name in times},
        retries=found["retries"],
    )


def lost_events(start: datetime, end: datetime) -> dict[str, int]:
    """The events that OPEN stopped sending from ``start`` until ``end``."""
    from apps.webhooks.models import WebhookEvent

    found: dict[str, int] = WebhookEvent.objects.filter(
        _within("finished_at", start, end), is_test=False
    ).aggregate(**{name: Count("pk", filter=Q(status=name)) for name in LOST})
    return found


def waiting_events() -> int:
    """The events not sent yet, those that wait for a retry to come included."""
    from apps.webhooks.models import WebhookEvent, WebhookEventStatus

    return WebhookEvent.objects.filter(
        status=WebhookEventStatus.PENDING, is_test=False
    ).count()


def endpoints(now: datetime) -> Endpoints:
    from apps.webhooks.models import WebhookEndpoint

    on = Q(disabled_at__isnull=True)
    resting = Q(resting_until__isnull=False, resting_until__gt=now)
    failing = Q(failing_since__isnull=False)
    awake = Q(resting_until__isnull=True) | Q(resting_until__lte=now)
    return Endpoints(
        **WebhookEndpoint.objects.aggregate(
            on=Count("pk", filter=on),
            resting=Count("pk", filter=on & resting),
            failing=Count("pk", filter=on & failing & awake),
            # As ``WebhookEndpoint.is_off_by_open`` says it.
            turned_off=Count(
                "pk", filter=Q(disabled_at__isnull=False, disabled_by_open=True)
            ),
        )
    )
