"""Webhook events, tries, and endpoints for the tests of the Delivery tab (#811).
Made-up data only."""

from datetime import UTC, datetime
from typing import Any

from apps.operations.collectors import (
    OLDEST_DUE_WEBHOOK_EVENT,
    OLDEST_WEBHOOK_WAIT,
    WEBHOOK_ENDPOINTS_IN_TROUBLE,
    WEBHOOK_ENDPOINTS_ON,
    WEBHOOK_ENDPOINTS_TURNED_OFF,
    WEBHOOK_EVENTS_WAITING,
)
from apps.operations.models import DailySample, Sample
from apps.webhooks.models import (
    WebhookDelivery,
    WebhookEndpoint,
    WebhookEvent,
    WebhookEventStatus,
)
from apps.webhooks.tests.factories import WebhookEndpointFactory, WebhookEventFactory


def store_no_webhooks(at: datetime) -> None:
    """The samples of a time at which no event waited and no endpoint was in
    trouble or turned off."""
    for metric in (
        WEBHOOK_EVENTS_WAITING,
        OLDEST_WEBHOOK_WAIT,
        OLDEST_DUE_WEBHOOK_EVENT,
        WEBHOOK_ENDPOINTS_IN_TROUBLE,
    ):
        for label in metric.labels:
            Sample.objects.create(metric=metric.name, label=label, at=at, value=0)
    zeros = dict.fromkeys(("minimum", "average", "maximum", "last", "total"), 0)
    for metric in (WEBHOOK_ENDPOINTS_TURNED_OFF, WEBHOOK_ENDPOINTS_ON):
        DailySample.objects.create(
            metric=metric.name, day=at.astimezone(UTC).date(), samples=1, **zeros
        )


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
