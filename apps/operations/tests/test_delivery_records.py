"""What the database tells about webhooks (#811, ADR 0165: OD2 to OD4). Made-up
data only."""

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from apps.operations import delivery_records
from apps.operations.tests import webhook_records as records
from apps.webhooks.models import DeliveryError, WebhookEventStatus
from config import response_times

pytestmark = pytest.mark.django_db

HOUR = timedelta(hours=1)
START = datetime(2026, 12, 25, 11, tzinfo=UTC)
END = START + HOUR
NOW = START + HOUR / 2
TICK = timedelta(microseconds=1)


def _results() -> dict[str, int]:
    found = delivery_records.webhook_tries(START, END)
    return {name: count for name, count in found.results.items() if count}


@pytest.mark.parametrize(
    ("values", "result"),
    [
        ({"status_code": 200}, "delivered"),
        ({"status_code": 299}, "delivered"),
        ({"status_code": 302}, "refused"),
        ({"status_code": 410}, "refused"),
        ({"status_code": 199}, "refused"),
        ({"status_code": 429}, "rate_limited"),
        ({"status_code": 500}, "server_error"),
        ({"status_code": 503}, "server_error"),
        ({"error": DeliveryError.TIMEOUT}, "timeout"),
        ({"error": DeliveryError.TLS}, "tls"),
        ({"error": DeliveryError.CONNECTION}, "connection"),
        ({"error": DeliveryError.PROTOCOL}, "protocol"),
        ({"error": DeliveryError.DNS}, "dns"),
        ({"error": DeliveryError.REFUSED}, "blocked"),
        ({"error": DeliveryError.INTERRUPTED}, "interrupted"),
        # The hour is read after the hard limit of every try in it.
        ({}, "interrupted"),
    ],
)
def test_each_try_has_one_result(values: dict[str, Any], result: str) -> None:
    records.tried(records.event(), NOW, **values)

    assert _results() == {result: 1}


def test_every_kind_of_error_has_a_result() -> None:
    of = records.event()
    for number, error in enumerate(DeliveryError, start=1):
        records.tried(of, NOW, error=error, attempt=number)

    found = _results()
    assert sum(found.values()) == len(DeliveryError)
    assert len(found) == len(DeliveryError)


def test_od2_the_results_are_the_labels() -> None:
    found = delivery_records.webhook_tries(START, END)

    assert tuple(found.results) == delivery_records.TRY_RESULTS
    assert tuple(found.times) == response_times.LABELS
    assert not any((*found.results.values(), *found.times.values(), found.retries))


def test_the_tries_of_an_hour_start_in_it() -> None:
    of = records.event()
    for at in (START - TICK, START, END - TICK, END):
        records.tried(of, at, status_code=200)

    assert _results() == {"delivered": 2}


def test_only_an_answer_has_a_response_time() -> None:
    of = records.event()
    records.tried(of, NOW, status_code=200, duration_ms=50)
    records.tried(of, NOW, status_code=500, duration_ms=51)
    records.tried(of, NOW, status_code=200, duration_ms=99_000)
    records.tried(of, NOW, error=DeliveryError.TIMEOUT, duration_ms=10_000)

    times = delivery_records.webhook_tries(START, END).times

    assert {name: count for name, count in times.items() if count} == {
        "to_50ms": 1,
        "to_100ms": 1,
        "over_25000ms": 1,
    }


def test_every_try_after_the_first_is_a_retry() -> None:
    of = records.event()
    for _ in range(3):
        records.tried(of, NOW, status_code=500)
    records.tried(records.event(), NOW, status_code=200)

    assert delivery_records.webhook_tries(START, END).retries == 2


def test_the_try_of_a_dropped_event_counts() -> None:
    of = records.event()
    records.tried(of, NOW, status_code=500)
    of.delete()

    assert _results() == {"server_error": 1}


def test_a_try_without_its_event_does_not_count_in_a_sandbox(settings: Any) -> None:
    """It may have been a test."""
    dropped = records.event()
    records.tried(dropped, NOW, status_code=500)
    dropped.delete()
    records.tried(records.event(), NOW, status_code=200)
    settings.OPEN_SANDBOX = settings.DEBUG = True

    assert _results() == {"delivered": 1}


def test_no_test_event_is_in_any_number() -> None:
    of = records.sandbox_event()
    records.tried(of, NOW, status_code=500, duration_ms=5)
    records.tried(of, NOW, status_code=500, duration_ms=5)
    records.ended(WebhookEventStatus.FAILED, NOW, test=True)
    records.ended(WebhookEventStatus.EXPIRED, NOW, test=True)

    found = delivery_records.webhook_tries(START, END)
    assert not any((*found.results.values(), *found.times.values(), found.retries))
    assert delivery_records.lost_events(START, END) == {"failed": 0, "expired": 0}
    assert delivery_records.waiting_events() == 0


def test_the_events_lost_in_an_hour_by_why() -> None:
    for at in (START - TICK, START, END - TICK, END):
        records.ended(WebhookEventStatus.FAILED, at)
    records.ended(WebhookEventStatus.EXPIRED, NOW)
    records.ended(WebhookEventStatus.DELIVERED, NOW)

    assert delivery_records.lost_events(START, END) == {"failed": 2, "expired": 1}


def test_a_waiting_event_waits_also_for_a_retry_to_come() -> None:
    records.event()
    records.event(next_attempt_at=NOW + HOUR * 1000)
    records.ended(WebhookEventStatus.DELIVERED, NOW)

    assert delivery_records.waiting_events() == 2


def test_the_state_of_each_endpoint_that_is_on() -> None:
    later, before = NOW + HOUR, NOW - HOUR
    records.endpoint()
    records.endpoint(resting_until=before)
    records.endpoint(resting_until=later, failing_since=before)
    records.endpoint(resting_until=NOW, failing_since=before)
    records.endpoint(failing_since=before)
    # Off by the partner, and off by OPEN.
    records.endpoint(disabled_at=before, failing_since=before, resting_until=later)
    records.endpoint(disabled_at=before, disabled_by_open=True, failing_since=before)
    # Turned on again by the release before #87.
    records.endpoint(disabled_by_open=True)

    assert delivery_records.endpoints(NOW) == delivery_records.Endpoints(
        on=6, resting=1, failing=2, turned_off=1
    )


def test_od3_no_query_reads_what_names_somebody() -> None:
    records.tried(records.event(), NOW, status_code=200)

    with CaptureQueriesContext(connection) as queries:
        delivery_records.webhook_tries(START, END)
        delivery_records.lost_events(START, END)
        delivery_records.waiting_events()
        delivery_records.endpoints(NOW)

    # One query for each, and each returns one row of counts.
    assert len(queries) == 4
    for query in queries.captured_queries:
        for name in (
            *("payload", '"url"', "secret", "event_type", "public_code"),
            *("client_id", "application", '"event_id"', "player", "match"),
        ):
            assert name not in query["sql"], name
        assert query["sql"].startswith("SELECT COUNT(")
