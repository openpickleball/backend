"""A resting endpoint's events are held by the partner, not stalled (#605).

A receiver's Retry-After rests an endpoint for up to an hour, and the
doubling rest up to ``WEBHOOK_REST_MAX_SECONDS``. While the endpoint
rests, and until the threshold has passed since the rest ended, its due
events are the partner's wait, so the public webhook status stays ``ok``.
Once the rest ended before the window, an untried due event is OPEN's
delay. Made-up data only.
"""

from collections.abc import Iterator
from datetime import datetime, timedelta

import pytest
from django.core.cache import cache
from django.test import Client, override_settings
from django.utils import timezone

from apps.webhooks.models import WebhookEndpoint, WebhookEvent
from apps.webhooks.tests.factories import WebhookEventFactory

pytestmark = pytest.mark.django_db

URL = "/api/v1/status/webhooks"
THRESHOLD = 2400


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    cache.clear()
    with override_settings(OPEN_WEBHOOK_DELAY_THRESHOLD_SECONDS=THRESHOLD):
        yield
    cache.clear()


@pytest.fixture
def now(monkeypatch: pytest.MonkeyPatch) -> datetime:
    moment = timezone.now()
    monkeypatch.setattr("apps.webhooks.status.timezone.now", lambda: moment)
    return moment


def _status() -> str:
    response = Client().get(URL)
    assert response.status_code == 200
    body: dict[str, str] = response.json()
    return body["status"]


def _event_long_due_at_endpoint_resting_until(
    now: datetime, resting_until: datetime
) -> None:
    event: WebhookEvent = WebhookEventFactory.create()
    WebhookEvent.objects.filter(pk=event.pk).update(
        next_attempt_at=now - timedelta(seconds=THRESHOLD * 2)
    )
    WebhookEndpoint.objects.filter(pk=event.endpoint_id).update(
        resting_until=resting_until
    )


def test_an_endpoint_still_resting_is_ok(now: datetime) -> None:
    _event_long_due_at_endpoint_resting_until(now, now + timedelta(minutes=20))

    assert _status() == "ok"


def test_an_endpoint_whose_rest_ended_inside_the_window_is_ok(now: datetime) -> None:
    _event_long_due_at_endpoint_resting_until(
        now, now - timedelta(seconds=THRESHOLD - 1)
    )

    assert _status() == "ok"


def test_an_endpoint_whose_rest_ended_before_the_window_is_delayed(
    now: datetime,
) -> None:
    _event_long_due_at_endpoint_resting_until(
        now, now - timedelta(seconds=THRESHOLD + 60)
    )

    assert _status() == "delayed"
