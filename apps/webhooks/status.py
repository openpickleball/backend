"""The public webhook status (#605, ADR 0112).

``delayed`` means some pending event has been due since at least
``OPEN_WEBHOOK_DELAY_THRESHOLD_SECONDS`` ago and no try started at its
endpoint in that time, and the endpoint has not been resting in that time
either: OPEN's sending stopped (the worker, the beat that queues due
events, or the queue). A partner's slow or failing receiver does not
count: its endpoint is being tried, it rests (after a failure or a
Retry-After, up to an hour), or its events wait for a retry time still
to come. Delivered, failed, and expired events never
count. One query, through the partial index ``webhooks_event_due_idx``
and ``webhooks_delivery_endpoint_idx``; nothing about the rows leaves
this module.
"""

from datetime import timedelta
from typing import Literal

from django.conf import settings
from django.db.models import Exists, OuterRef, Q
from django.utils import timezone

from apps.webhooks.models import WebhookDelivery, WebhookEvent, WebhookEventStatus


def webhook_status() -> Literal["ok", "delayed"]:
    """``delayed`` when an event has waited the threshold, untried."""
    cutoff = timezone.now() - timedelta(
        seconds=settings.OPEN_WEBHOOK_DELAY_THRESHOLD_SECONDS
    )
    tried_since = WebhookDelivery.objects.filter(
        endpoint=OuterRef("endpoint_id"), started_at__gt=cutoff
    )
    # A resting endpoint's events wait on the partner (a Retry-After rests
    # it for up to an hour), so the stall counts from the rest's end too.
    rested_before = Q(endpoint__resting_until__isnull=True) | Q(
        endpoint__resting_until__lt=cutoff
    )
    stalled = WebhookEvent.objects.filter(
        rested_before,
        ~Exists(tried_since),
        status=WebhookEventStatus.PENDING,
        next_attempt_at__lte=cutoff,
    )
    if stalled.exists():
        return "delayed"
    return "ok"
