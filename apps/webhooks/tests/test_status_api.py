"""The public webhook status, GET /api/v1/status/webhooks (#605, ADR 0112).

It needs no sign-in, is throttled per client IP only, is never cached,
and holds one field, ``status``. ``delayed`` means a pending event has
been due for longer than ``OPEN_WEBHOOK_DELAY_THRESHOLD_SECONDS`` and no
try started at its endpoint in that time: OPEN stopped sending. A
partner's slow or failing receiver (its endpoint is being tried, its
events wait for a retry time still to come, or the endpoint rests after
failures, for up to an hour when the receiver asks with Retry-After) is
not OPEN's delay. Made-up data only.
"""

import json
from collections.abc import Iterator
from datetime import datetime, timedelta
from typing import Any

import pytest
from django.core.cache import cache
from django.db import connection
from django.test import Client, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.webhooks.models import (
    WebhookDelivery,
    WebhookEndpoint,
    WebhookEvent,
    WebhookEventStatus,
)
from apps.webhooks.tests.factories import (
    WebhookDeliveryFactory,
    WebhookEventFactory,
)

pytestmark = pytest.mark.django_db

URL = "/api/v1/status/webhooks"
THRESHOLD = 3600


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    cache.clear()
    with override_settings(OPEN_WEBHOOK_DELAY_THRESHOLD_SECONDS=THRESHOLD):
        yield
    cache.clear()


def _get(**headers: str) -> Any:
    return Client().get(URL, headers=headers)


def _status() -> str:
    response = _get()
    assert response.status_code == 200
    body: dict[str, str] = response.json()
    return body["status"]


def _ago(seconds: int) -> datetime:
    return timezone.now() - timedelta(seconds=seconds)


def _due_event(due_at: datetime, **kwargs: Any) -> WebhookEvent:
    event: WebhookEvent = WebhookEventFactory.create(**kwargs)
    WebhookEvent.objects.filter(pk=event.pk).update(next_attempt_at=due_at)
    event.refresh_from_db()
    return event


def _try_at(event: WebhookEvent, started_at: datetime) -> WebhookDelivery:
    delivery: WebhookDelivery = WebhookDeliveryFactory.create(
        webhook_event=event, attempt=event.attempts + 1
    )
    WebhookDelivery.objects.filter(pk=delivery.pk).update(started_at=started_at)
    WebhookEvent.objects.filter(pk=event.pk).update(attempts=event.attempts + 1)
    event.refresh_from_db()
    return delivery


# ok


def test_no_event_is_ok() -> None:
    assert _status() == "ok"


def test_an_event_due_recently_is_ok() -> None:
    _due_event(_ago(THRESHOLD - 60))

    assert _status() == "ok"


def test_an_event_waiting_for_a_retry_time_to_come_is_ok() -> None:
    event = _due_event(timezone.now() + timedelta(seconds=600))
    # Created long ago and tried long ago: it waits on its retry schedule.
    WebhookEvent.objects.filter(pk=event.pk).update(created_at=_ago(THRESHOLD * 5))
    _try_at(event, _ago(THRESHOLD * 2))

    assert _status() == "ok"


@pytest.mark.parametrize(
    "status",
    [
        WebhookEventStatus.DELIVERED,
        WebhookEventStatus.FAILED,
        WebhookEventStatus.EXPIRED,
    ],
)
def test_a_finished_event_never_counts(status: WebhookEventStatus) -> None:
    event: WebhookEvent = WebhookEventFactory.create()
    WebhookEvent.objects.filter(pk=event.pk).update(
        status=status,
        next_attempt_at=None,
        finished_at=_ago(THRESHOLD * 2),
        created_at=_ago(THRESHOLD * 3),
    )

    assert _status() == "ok"


def test_a_slow_receiver_whose_endpoint_was_tried_recently_is_ok() -> None:
    # The endpoint is being tried within the window: the partner's
    # receiver is slow or failing, not OPEN.
    waiting = _due_event(_ago(THRESHOLD * 2))
    other = WebhookEventFactory.create(endpoint=waiting.endpoint)
    _try_at(other, _ago(60))

    assert _status() == "ok"


# delayed


def test_an_event_due_past_the_threshold_with_no_try_is_delayed() -> None:
    _due_event(_ago(THRESHOLD + 60))

    assert _status() == "delayed"


def test_an_endpoint_last_tried_before_the_window_is_delayed() -> None:
    event = _due_event(_ago(THRESHOLD + 60))
    _try_at(event, _ago(THRESHOLD + 120))
    WebhookEvent.objects.filter(pk=event.pk).update(
        next_attempt_at=_ago(THRESHOLD + 60)
    )

    assert _status() == "delayed"


def test_a_recent_try_at_another_endpoint_does_not_hide_the_delay() -> None:
    _due_event(_ago(THRESHOLD * 2))
    elsewhere = WebhookEventFactory.create()
    _try_at(elsewhere, _ago(60))

    assert _status() == "delayed"


def test_an_event_due_exactly_at_the_threshold_is_ok(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # As the rating status: delayed only when longer than the threshold.
    now = timezone.now()
    monkeypatch.setattr("apps.webhooks.status.timezone.now", lambda: now)
    event = _due_event(now - timedelta(seconds=THRESHOLD))
    assert _status() == "ok"

    WebhookEvent.objects.filter(pk=event.pk).update(
        next_attempt_at=now - timedelta(seconds=THRESHOLD + 1)
    )
    assert _status() == "delayed"


def test_a_try_exactly_at_the_cutoff_is_inside_the_window(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = timezone.now()
    monkeypatch.setattr("apps.webhooks.status.timezone.now", lambda: now)
    event = _due_event(now - timedelta(seconds=THRESHOLD * 2))
    delivery = _try_at(event, now - timedelta(seconds=THRESHOLD + 1))
    WebhookEvent.objects.filter(pk=event.pk).update(
        next_attempt_at=now - timedelta(seconds=THRESHOLD * 2)
    )
    assert _status() == "delayed"

    WebhookDelivery.objects.filter(pk=delivery.pk).update(
        started_at=now - timedelta(seconds=THRESHOLD)
    )
    assert _status() == "ok"


def test_a_rest_ending_exactly_at_the_cutoff_is_inside_the_window(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = timezone.now()
    monkeypatch.setattr("apps.webhooks.status.timezone.now", lambda: now)
    event = _due_event(now - timedelta(seconds=THRESHOLD * 2))
    endpoint = WebhookEndpoint.objects.filter(pk=event.endpoint_id)
    endpoint.update(resting_until=now - timedelta(seconds=THRESHOLD + 1))
    assert _status() == "delayed"

    endpoint.update(resting_until=now - timedelta(seconds=THRESHOLD))
    assert _status() == "ok"


def test_a_changed_threshold_applies_on_the_next_request() -> None:
    _due_event(_ago(THRESHOLD + 60))
    assert _status() == "delayed"

    with override_settings(OPEN_WEBHOOK_DELAY_THRESHOLD_SECONDS=THRESHOLD * 2):
        assert _status() == "ok"


# What the response holds


def test_the_response_holds_only_the_status() -> None:
    event = _due_event(_ago(THRESHOLD + 60))

    response = _get()

    assert set(response.json()) == {"status"}
    text = response.content.decode()
    assert str(event.event_id) not in text
    assert str(event.endpoint.public_code) not in text
    assert "hooks.example.com" not in text


def test_the_body_reads_as_the_status_page_matches_it() -> None:
    _due_event(_ago(THRESHOLD + 60))

    assert b'"status": "delayed"' in _get().content


def test_the_response_is_never_cached() -> None:
    assert "no-store" in _get()["Cache-Control"]


def test_it_needs_no_sign_in() -> None:
    assert _get().status_code == 200


def test_it_runs_one_query() -> None:
    event = _due_event(_ago(THRESHOLD * 2))
    _try_at(WebhookEventFactory.create(endpoint=event.endpoint), _ago(60))

    with CaptureQueriesContext(connection) as queries:
        assert _status() == "ok"

    assert len(queries.captured_queries) == 1
    sql = queries.captured_queries[0]["sql"]
    assert "webhooks_webhookevent" in sql
    assert "webhooks_webhookdelivery" in sql


# Throttle


@override_settings(
    API_CLIENT_IP_THROTTLE_PER_MINUTE=2, API_CLIENT_IP_THROTTLE_PER_DAY=100
)
def test_it_is_throttled_per_client_ip() -> None:
    first = {"do-connecting-ip": "203.0.113.7"}
    statuses = [_get(**first).status_code for _ in range(3)]

    assert statuses == [200, 200, 429]
    assert _get(**first)["Retry-After"]
    assert _get(**{"do-connecting-ip": "203.0.113.8"}).status_code == 200


# The OpenAPI document


def test_the_document_names_the_operation() -> None:
    from config.api import api

    document = json.loads(json.dumps(api.get_openapi_schema()))
    operation = document["paths"]["/api/v1/status/webhooks"]["get"]

    assert operation["operationId"] == "status_webhooks"
    assert "security" not in operation
    assert "429" in operation["responses"]
