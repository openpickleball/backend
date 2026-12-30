"""Webhook events, tries, and endpoints for the tests of the Delivery tab (#811).
Made-up data only."""

from datetime import datetime
from typing import Any

from apps.webhooks.models import (
    WebhookDelivery,
    WebhookEndpoint,
    WebhookEvent,
    WebhookEventStatus,
)
from apps.webhooks.tests.factories import WebhookEndpointFactory, WebhookEventFactory


def endpoint(**values: Any) -> WebhookEndpoint:
    found: WebhookEndpoint = WebhookEndpointFactory.create(**values)
    return found


def event(at: WebhookEndpoint | None = None, **values: Any) -> WebhookEvent:
    """A waiting event. ``values`` go past every check but the database's."""
    found: WebhookEvent = WebhookEventFactory.create(endpoint=at or endpoint())
    if values:
        WebhookEvent.objects.filter(pk=found.pk).update(**values)
        found.refresh_from_db()
    return found


def sandbox_event(at: WebhookEndpoint | None = None, **values: Any) -> WebhookEvent:
    """A Webhook Test Event of a sandbox."""
    return event(at, is_test=True, match=None, **values)


def ended(
    status: WebhookEventStatus, at: datetime, *, test: bool = False
) -> WebhookEvent:
    create = sandbox_event if test else event
    return create(status=status, next_attempt_at=None, finished_at=at)


def tried(of: WebhookEvent, started_at: datetime, **values: Any) -> WebhookDelivery:
    """The next try of an event, with no result unless ``values`` has one."""
    number = of.deliveries.count() + 1
    return WebhookDelivery.objects.create(
        webhook_event=of,
        event_id=of.event_id,
        endpoint=of.endpoint,
        event_type=of.event_type,
        started_at=started_at,
        **{"attempt": number, **values},
    )
