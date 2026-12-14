"""One short outage, then no events for days, then one more failure must
not turn an endpoint off (#87, ADR 0137).

OPEN learns that an endpoint works only when it sends something, so the 72
hours ran on through the quiet time. The events one bad deploy cost then
counted as if the endpoint had failed all along. Made-up data only.
"""

from datetime import UTC, datetime, time, timedelta

import pytest
from django.utils import timezone

from apps.audit.models import AuditEvent
from apps.emails.models import QueuedEmail
from apps.webhooks import tasks
from apps.webhooks.models import WebhookEndpoint, WebhookEvent, WebhookEventStatus
from apps.webhooks.tests.builders import match_event
from apps.webhooks.tests.receiver import FakeReceiver

pytestmark = pytest.mark.django_db


def test_an_outage_a_quiet_time_and_one_more_failure_keep_it_on(
    webhook_receiver: FakeReceiver,
) -> None:
    webhook_receiver.otherwise = 404
    first = match_event()
    for event in (first, *(match_event(first.endpoint) for _ in range(4))):
        tasks.deliver_event(event.pk)
    # The five refusals were at noon UTC, at least 73 hours ago.
    noon = datetime.combine(
        (timezone.now() - timedelta(hours=73 + 12)).astimezone(UTC).date(),
        time(12),
        tzinfo=UTC,
    )
    assert timezone.now() - noon >= timedelta(hours=73)
    WebhookEndpoint.objects.update(failing_since=noon)
    lost = WebhookEvent.objects.filter(status=WebhookEventStatus.FAILED)
    assert lost.update(finished_at=noon + timedelta(minutes=5)) == 5

    tasks.deliver_event(match_event(first.endpoint).pk)

    assert lost.count() == 6
    endpoint = WebhookEndpoint.objects.get()
    assert endpoint.failing_since == noon
    assert endpoint.is_active
    assert not AuditEvent.objects.exists()
    assert not QueuedEmail.objects.exists()
