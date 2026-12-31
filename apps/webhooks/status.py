"""The public webhook status (#605, ADR 0112).

``delayed`` means some pending event has been due for longer than
``OPEN_WEBHOOK_DELAY_THRESHOLD_SECONDS``, and in that time no try started
at its endpoint and the endpoint did not rest: OPEN's sending stopped
(the worker, the beat that queues due events, or the queue). A partner's
slow or failing receiver does not count: its endpoint is being tried, it
rests (after a failure, or up to an hour from a Retry-After), or its
events wait for a retry time still to come. Delivered, failed, and
expired events never count. The status is one query, through the partial
index ``webhooks_event_due_idx`` and ``webhooks_delivery_endpoint_idx``.
``due_waits()`` is another one, for the Operations dashboard (#811).
Nothing about the rows but times leaves this module.
"""

from dataclasses import dataclass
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


@dataclass(frozen=True, slots=True)
class DueWaits:
    """How long the events that are due have waited. Zero when none is due."""

    # The longest time without a try at the event's endpoint and without a rest
    # of it. ``webhook_status()`` is ``delayed`` exactly when it is over the
    # threshold. Any try at the endpoint starts it again.
    untried: timedelta
    # The time since the oldest one was due, tried or not. It shows a backlog at
    # an endpoint that is busy or rests.
    oldest_due: timedelta


def due_waits(now: datetime) -> DueWaits:
    """Both waits, by one query (#811).

    A Webhook Test Event of a sandbox never counts here (ADR 0165), which is the
    one difference from ``webhook_status()``.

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
    untried = oldest_due = timedelta(0)
    for due, rested, tried in endpoints:
        since = max(at for at in (due, rested, tried) if at is not None)
        # An endpoint may rest until a time to come, so this can be below zero.
        untried = max(untried, now - since)
        oldest_due = max(oldest_due, now - due)
    return DueWaits(untried, oldest_due)
