"""An event that expires must end its unfinished try too (#86).

A worker killed in the middle of a try leaves a record with no result. The
next claim marks it ``interrupted``, but an event that expires first is
never claimed again, so its record looked like a try that still runs.
Made-up data only.
"""

from datetime import timedelta

import pytest
from django.conf import settings
from django.utils import timezone

from apps.webhooks import tasks
from apps.webhooks.models import (
    DeliveryError,
    WebhookDelivery,
    WebhookEvent,
    WebhookEventStatus,
)
from apps.webhooks.tests.builders import match_event
from apps.webhooks.tests.factories import WebhookDeliveryFactory

pytestmark = pytest.mark.django_db


def test_the_try_of_a_killed_worker_is_interrupted_when_its_event_expires() -> None:
    event = match_event()
    answered = WebhookDeliveryFactory.create(
        webhook_event=event, attempt=1, duration_ms=5, status_code=500
    )
    timed_out = WebhookDeliveryFactory.create(
        webhook_event=event, attempt=2, duration_ms=5, error=DeliveryError.TIMEOUT
    )
    killed = WebhookDeliveryFactory.create(webhook_event=event, attempt=3)
    WebhookEvent.objects.filter(pk=event.pk).update(
        attempts=3,
        created_at=timezone.now()
        - timedelta(hours=settings.WEBHOOK_SEND_WINDOW_HOURS, minutes=1),
        next_attempt_at=timezone.now() - timedelta(seconds=1),
    )
    # Another event's try is running.
    running = WebhookDeliveryFactory.create(webhook_event=match_event())

    tasks.send_due_events()

    event.refresh_from_db()
    assert event.status == WebhookEventStatus.EXPIRED
    errors = dict(WebhookDelivery.objects.values_list("pk", "error"))
    assert errors == {
        answered.pk: "",
        timed_out.pk: DeliveryError.TIMEOUT,
        killed.pk: DeliveryError.INTERRUPTED,
        running.pk: "",
    }
