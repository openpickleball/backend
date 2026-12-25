"""An endpoint that never answers must not break its own record (#86).

``failures_in_a_row`` is a small integer and grew with every failure. At
32767 the database refused the next one, so no try to that endpoint was
recorded again and each was sent until its lease ran out. Made-up data only.
"""

import pytest
from django.utils import timezone

from apps.webhooks import tasks
from apps.webhooks.models import WebhookDelivery, WebhookEndpoint
from apps.webhooks.tests.builders import match_event
from apps.webhooks.tests.receiver import FakeReceiver

pytestmark = pytest.mark.django_db

SMALL_INTEGER_LIMIT = 32767


def test_a_failure_at_the_columns_limit_is_still_recorded(
    webhook_receiver: FakeReceiver,
) -> None:
    webhook_receiver.answers = [500]
    event = match_event()
    WebhookEndpoint.objects.update(failures_in_a_row=SMALL_INTEGER_LIMIT)

    tasks.deliver_event(event.pk)

    assert WebhookDelivery.objects.get().status_code == 500
    endpoint = WebhookEndpoint.objects.get()
    assert 0 < endpoint.failures_in_a_row < SMALL_INTEGER_LIMIT
    assert endpoint.resting_until is not None
    assert endpoint.resting_until > timezone.now()
