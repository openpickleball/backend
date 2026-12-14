"""Turning off an endpoint that keeps failing (#87, ADR 0137): since when
it fails, and when OPEN turns it off. Made-up data only."""

from datetime import timedelta

import pytest
from django.utils import timezone

from apps.outbound_http.client import (
    DestinationRefused,
    FailureReason,
    OutboundRequestFailed,
    RefusalReason,
)
from apps.webhooks import tasks
from apps.webhooks.models import WebhookEndpoint
from apps.webhooks.tests.builders import make_due, match_event
from apps.webhooks.tests.receiver import Answer, FakeReceiver

pytestmark = pytest.mark.django_db

# Every kind of failed try: no answer, a URL OPEN may not use, and each
# kind of answer but a 2xx.
FAILURES: list[Answer] = [
    OutboundRequestFailed(FailureReason.TIMEOUT),
    OutboundRequestFailed(FailureReason.CONNECTION),
    OutboundRequestFailed(FailureReason.TLS),
    DestinationRefused(RefusalReason.DNS),
    DestinationRefused(RefusalReason.ADDRESS),
    ValueError("made up"),
    103,
    301,
    400,
    401,
    404,
    408,
    410,
    429,
    500,
    503,
]


def _stored() -> WebhookEndpoint:
    return WebhookEndpoint.objects.get()


# Since when an endpoint fails


@pytest.mark.parametrize("answer", FAILURES, ids=repr)
def test_a_failed_try_stores_since_when_the_endpoint_fails(
    answer: Answer, webhook_receiver: FakeReceiver
) -> None:
    webhook_receiver.answers = [answer]
    before = timezone.now()

    tasks.deliver_event(match_event().pk)

    failing_since = _stored().failing_since
    assert failing_since is not None
    assert before <= failing_since <= timezone.now()


def test_the_event_a_try_ends_is_not_older_than_the_failures(
    webhook_receiver: FakeReceiver,
) -> None:
    """Else the first lost event would not be counted."""
    webhook_receiver.answers = [404]
    event = match_event()

    tasks.deliver_event(event.pk)

    event.refresh_from_db()
    failing_since = _stored().failing_since
    assert failing_since is not None
    assert event.finished_at is not None
    assert event.finished_at >= failing_since


@pytest.mark.parametrize("answer", [404, 500, DestinationRefused(RefusalReason.DNS)])
def test_a_later_failure_keeps_the_first_time(
    answer: Answer, webhook_receiver: FakeReceiver
) -> None:
    webhook_receiver.answers = [answer]
    event = match_event()
    since = timezone.now() - timedelta(hours=5)
    WebhookEndpoint.objects.update(failing_since=since)

    tasks.deliver_event(event.pk)

    assert _stored().failing_since == since


@pytest.mark.parametrize("failure", [404, 500, ValueError("made up")])
def test_a_2xx_ends_the_failures(
    failure: Answer, webhook_receiver: FakeReceiver
) -> None:
    """Also after a refusal, which lets the endpoint rest for no time, so
    only ``failing_since`` is set."""
    webhook_receiver.answers = [failure, 204]
    first = match_event()
    tasks.deliver_event(first.pk)
    assert _stored().failing_since is not None
    second = match_event(first.endpoint)
    make_due(second)

    tasks.deliver_event(second.pk)

    assert _stored().failing_since is None


@pytest.mark.parametrize("refusal", [301, 404, 410])
def test_a_refusal_still_ends_the_rest(
    refusal: int, webhook_receiver: FakeReceiver
) -> None:
    """What #86 decided about a rest stays: an endpoint that answers, even
    with a refusal, need not rest. It still has not taken an event."""
    webhook_receiver.answers = [500, refusal]
    event = match_event()
    tasks.deliver_event(event.pk)
    make_due(event)

    tasks.deliver_event(event.pk)

    endpoint = _stored()
    assert (endpoint.failures_in_a_row, endpoint.resting_until) == (0, None)
    assert endpoint.failing_since is not None
