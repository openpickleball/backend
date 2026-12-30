"""The public webhook status (#605, ADR 0112).

``delayed`` means some pending event has been due for longer than
``OPEN_WEBHOOK_DELAY_THRESHOLD_SECONDS``, and in that time no try started
at its endpoint and the endpoint did not rest: OPEN's sending stopped
(the worker, the beat that queues due events, or the queue). A partner's
slow or failing receiver does not count: its endpoint is being tried, it
rests (after a failure, or up to an hour from a Retry-After), or its
events wait for a retry time still to come. Delivered, failed, and
expired events never count. One query, through the partial index
``webhooks_event_due_idx`` and ``webhooks_delivery_endpoint_idx``;
nothing about the rows leaves this module.
"""

from datetime import datetime, timedelta
from typing import Literal

from django.conf import settings
from django.db.models import Exists, F, Min, OuterRef, Q, QuerySet, Subquery
from django.utils import timezone

from apps.webhooks.models import WebhookDelivery, WebhookEvent, WebhookEventStatus


def _due_before(at: datetime) -> "QuerySet[WebhookEvent]":
    """The pending events that were due before ``at``."""
    return WebhookEvent.objects.filter(
        status=WebhookEventStatus.PENDING, next_attempt_at__lt=at
    )


def _tries_at_its_endpoint() -> "QuerySet[WebhookDelivery]":
    """The tries at the endpoint of the outer row, for any of its events."""
    return WebhookDelivery.objects.filter(endpoint=OuterRef("endpoint_id"))


def webhook_status() -> Literal["ok", "delayed"]:
    """``delayed`` when an event has waited longer than the threshold, untried."""
    cutoff = timezone.now() - timedelta(
        seconds=settings.OPEN_WEBHOOK_DELAY_THRESHOLD_SECONDS
    )
    tried_since = _tries_at_its_endpoint().filter(started_at__gte=cutoff)
    # A resting endpoint's events wait on the partner (a Retry-After rests
    # it for up to an hour), so the stall counts from the rest's end too.
    rested_before = Q(endpoint__resting_until__isnull=True) | Q(
        endpoint__resting_until__lt=cutoff
    )
    stalled = _due_before(cutoff).filter(rested_before, ~Exists(tried_since))
    if stalled.exists():
        return "delayed"
    return "ok"


def longest_wait(now: datetime) -> timedelta:
    """How long the longest-waiting event has waited on OPEN (#811).

    The rule is the one of ``webhook_status()``: an event waits since the latest
    of the time it was due, the last try at its endpoint, and the end of the
    endpoint's rest. So the status is ``delayed`` exactly when this is over the
    threshold. Zero when no event waits. The one difference is a Webhook Test
    Event of a sandbox, which never counts here (ADR 0165).

    Events of one endpoint share its tries and its rest, so the one that was due
    first waits longest, and the database returns one row for each endpoint.
    """
    last_try = _tries_at_its_endpoint().order_by("-started_at").values("started_at")
    endpoints = (
        _due_before(now)
        .filter(is_test=False)
        .order_by()
        .values("endpoint_id")
        .annotate(
            due=Min("next_attempt_at"),
            rested=F("endpoint__resting_until"),
            tried=Subquery(last_try[:1]),
        )
        .values_list("due", "rested", "tried")
    )
    # An endpoint may rest until a time to come.
    longest = timedelta(0)
    for times in endpoints:
        longest = max(longest, now - max(at for at in times if at is not None))
    return longest
