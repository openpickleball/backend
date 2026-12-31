"""How long the webhook events that are due have waited (#811).

The time without a try follows the rule of the public status, so the two always
agree. Made-up data
only."""

from datetime import datetime, timedelta
from typing import Any
from unittest import mock

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.operations.thresholds import webhook_delay
from apps.webhooks.models import (
    WebhookDelivery,
    WebhookEndpoint,
    WebhookEvent,
    WebhookEventStatus,
)
from apps.webhooks.status import DueWaits, due_waits, webhook_status
from apps.webhooks.tests.factories import (
    WebhookDeliveryFactory,
    WebhookEndpointFactory,
    WebhookEventFactory,
)

pytestmark = pytest.mark.django_db

NOW = datetime(2026, 3, 9, 11, 20, tzinfo=timezone.get_fixed_timezone(0))
LIMIT = timedelta(hours=1)
SECOND = timedelta(seconds=1)


@pytest.fixture(autouse=True)
def _limit(settings: Any) -> None:
    settings.OPEN_WEBHOOK_DELAY_THRESHOLD_SECONDS = LIMIT.total_seconds()


def _due(ago: timedelta, endpoint: WebhookEndpoint | None = None) -> WebhookEvent:
    event: WebhookEvent = WebhookEventFactory.create(
        endpoint=endpoint or WebhookEndpointFactory.create()
    )
    WebhookEvent.objects.filter(pk=event.pk).update(next_attempt_at=NOW - ago)
    return event


def _tried(endpoint: WebhookEndpoint, ago: timedelta) -> None:
    event = WebhookEventFactory.create(endpoint=endpoint)
    delivery = WebhookDeliveryFactory.create(webhook_event=event)
    WebhookDelivery.objects.filter(pk=delivery.pk).update(started_at=NOW - ago)
    WebhookEvent.objects.filter(pk=event.pk).update(
        status=WebhookEventStatus.DELIVERED, next_attempt_at=None, finished_at=NOW - ago
    )


def _rest_until(endpoint: WebhookEndpoint, ago: timedelta) -> None:
    WebhookEndpoint.objects.filter(pk=endpoint.pk).update(resting_until=NOW - ago)


def _status() -> str:
    with mock.patch("apps.webhooks.status.timezone.now", return_value=NOW):
        return webhook_status()


def test_no_event_waits_for_no_time() -> None:
    assert due_waits(NOW).untried == timedelta(0)
    assert _status() == "ok"


@pytest.mark.parametrize("over", [-SECOND, timedelta(0), SECOND])
@pytest.mark.parametrize("last", ["due", "tried", "rested"])
def test_the_wait_counts_from_the_latest_thing_that_was_not_open(
    last: str, over: timedelta
) -> None:
    """The time the event was due, the last try, or the end of a rest."""
    long_ago = LIMIT * 5
    since = {"due": long_ago, "tried": long_ago, "rested": long_ago}
    since[last] = LIMIT + over
    event = _due(since["due"])
    _tried(event.endpoint, since["tried"])
    _rest_until(event.endpoint, since["rested"])

    assert due_waits(NOW).untried == LIMIT + over
    assert _status() == ("delayed" if over > timedelta(0) else "ok")


@pytest.mark.parametrize("case", ["future retry", "resting"])
def test_an_event_that_does_not_wait_on_open_is_zero(case: str) -> None:
    event = _due(-SECOND * 600 if case == "future retry" else LIMIT * 5)
    if case == "resting":
        _rest_until(event.endpoint, -SECOND * 600)

    assert due_waits(NOW).untried == timedelta(0)
    assert _status() == "ok"


def test_a_try_at_one_endpoint_does_not_hide_the_wait_at_another() -> None:
    busy = _due(LIMIT * 9)
    _tried(busy.endpoint, SECOND)
    _due(LIMIT * 2)
    _due(LIMIT * 3)

    assert due_waits(NOW).untried == LIMIT * 3
    assert _status() == "delayed"


def test_the_longest_waiting_event_of_an_endpoint_counts() -> None:
    first = _due(LIMIT * 2)
    _due(LIMIT / 2, first.endpoint)

    assert due_waits(NOW).untried == LIMIT * 2


def test_a_finished_event_does_not_wait() -> None:
    _tried(WebhookEndpointFactory.create(), LIMIT * 5)

    assert due_waits(NOW).untried == timedelta(0)


def test_a_test_event_of_the_sandbox_never_counts() -> None:
    event = _due(LIMIT * 5)
    WebhookEvent.objects.filter(pk=event.pk).update(is_test=True, match=None)

    assert due_waits(NOW).untried == timedelta(0)


def test_the_oldest_due_event_counts_from_when_it_was_due() -> None:
    """A try at its endpoint and a rest of it change nothing."""
    assert due_waits(NOW) == DueWaits(timedelta(0), timedelta(0))
    busy = _due(LIMIT * 5)
    _due(LIMIT * 2, busy.endpoint)
    _due(LIMIT * 3)
    _due(-LIMIT)
    _tried(busy.endpoint, SECOND * 40)

    assert due_waits(NOW) == DueWaits(LIMIT * 3, LIMIT * 5)

    _rest_until(busy.endpoint, -LIMIT)
    assert due_waits(NOW) == DueWaits(LIMIT * 3, LIMIT * 5)


def test_it_is_one_query_that_reads_no_body_or_secret() -> None:
    for _ in range(3):
        _due(LIMIT)

    with CaptureQueriesContext(
        connection,
    ) as queries:
        due_waits(NOW)

    [query] = queries.captured_queries
    for column in ("payload", '"url"', "secret", "event_type", "public_code"):
        assert column not in query["sql"]


def test_the_limit_is_the_one_of_the_public_status() -> None:
    assert webhook_delay() == LIMIT
