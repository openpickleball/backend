"""One application's slow endpoints must not hold the one worker (#86).

The time share was counted per endpoint, so one application with five
endpoints that answer 200 after 11 seconds had five shares. The minute's
run put the longest due event first, so those endpoints always went before
another application's retry, whose message then expired in the queue.
A try counted from its start, so a long one was forgotten too early.
Made-up data only.
"""

from datetime import timedelta
from typing import Any

import pytest
from django.utils import timezone

from apps.partners.tests.factories import approved_application
from apps.webhooks import tasks
from apps.webhooks.models import WebhookDelivery, WebhookEndpoint, WebhookEvent
from apps.webhooks.tests.builders import endpoint_for, match_event
from apps.webhooks.tests.factories import WebhookDeliveryFactory
from apps.webhooks.tests.receiver import FakeReceiver

pytestmark = pytest.mark.django_db


def _was_tried(
    endpoint: WebhookEndpoint, *, ago: timedelta, seconds: float = 11
) -> None:
    """A try to ``endpoint`` that started ``ago`` and took ``seconds``."""
    WebhookDeliveryFactory.create(
        webhook_event=None,
        event_id="0b8f1c52-6a53-4c0e-9d0a-3f6f1d1b7a12",
        endpoint=endpoint,
        event_type="match.confirmed",
        started_at=timezone.now() - ago,
        duration_ms=round(seconds * 1000),
        status_code=200,
    )


def _due(endpoint: WebhookEndpoint, *, since: timedelta) -> WebhookEvent:
    event = match_event(endpoint)
    WebhookEvent.objects.filter(pk=event.pk).update(
        attempts=1, next_attempt_at=timezone.now() - since
    )
    return event


@pytest.fixture
def slow() -> list[WebhookEndpoint]:
    application = approved_application()
    return [endpoint_for(application) for _ in range(5)]


def test_another_applications_retry_goes_before_slow_endpoints_just_tried(
    slow: list[WebhookEndpoint], monkeypatch: pytest.MonkeyPatch
) -> None:
    queued: list[int] = []

    def apply_async(args: tuple[int], **options: Any) -> None:
        queued.extend(args)

    monkeypatch.setattr(tasks.deliver_event, "apply_async", apply_async)
    for n, endpoint in enumerate(slow):
        _was_tried(endpoint, ago=timedelta(seconds=90 + n))
        for hours in (3, 2):
            _due(endpoint, since=timedelta(hours=hours))
    other = endpoint_for(approved_application())
    _was_tried(other, ago=timedelta(minutes=5), seconds=0.1)
    retry = _due(other, since=timedelta(seconds=1))

    tasks.send_due_events()

    assert queued[0] == retry.pk
    assert len(queued) == 11


def test_one_applications_endpoints_take_turns(
    slow: list[WebhookEndpoint], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The one tried longest ago first, not the one due longest."""
    queued: list[int] = []

    def apply_async(args: tuple[int], **options: Any) -> None:
        queued.extend(args)

    monkeypatch.setattr(tasks.deliver_event, "apply_async", apply_async)
    never, *tried = slow
    events = []
    for n, endpoint in enumerate(tried):
        _was_tried(endpoint, ago=timedelta(minutes=10 + n))
        events.append(_due(endpoint, since=timedelta(hours=9 - n)))
    first = _due(never, since=timedelta(seconds=1))

    tasks.send_due_events()

    assert queued == [first.pk, *(event.pk for event in reversed(events))]


def test_an_applications_endpoints_share_one_part_of_the_minute(
    slow: list[WebhookEndpoint], webhook_receiver: FakeReceiver
) -> None:
    for endpoint in slow[:3]:
        _was_tried(endpoint, ago=timedelta(seconds=40))
    waiting = match_event(slow[3])
    other = match_event()

    tasks.deliver_event(waiting.pk)
    tasks.deliver_event(other.pk)

    # 33 seconds are spent. The event waits and uses up no try.
    waiting.refresh_from_db()
    assert waiting.attempts == 0
    other.refresh_from_db()
    assert other.attempts == 1
    assert len(webhook_receiver.requests) == 1

    # A minute after they ended, the application may go on.
    WebhookDelivery.objects.filter(webhook_event=None).update(
        started_at=timezone.now() - timedelta(seconds=72)
    )
    tasks.deliver_event(waiting.pk)
    waiting.refresh_from_db()
    assert waiting.attempts == 1


def test_a_long_try_counts_for_the_minute_after_its_end(
    slow: list[WebhookEndpoint], webhook_receiver: FakeReceiver
) -> None:
    """A name that resolves slowly can make a try take over a minute."""
    _was_tried(slow[0], ago=timedelta(seconds=75), seconds=70)
    waiting = match_event(slow[0])

    tasks.deliver_event(waiting.pk)

    assert webhook_receiver.requests == []
