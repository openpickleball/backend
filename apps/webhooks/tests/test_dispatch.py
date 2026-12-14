"""Queuing the webhook events that are due (#86, ADR 0136): the waits
between tries, and the events whose queue message was lost. Made-up data
only."""

import logging
from datetime import timedelta
from typing import Any

import pytest
from celery.schedules import crontab
from django.conf import settings
from django.test import override_settings
from django.utils import timezone
from kombu.exceptions import OperationalError

from apps.partners.tests.factories import approved_application
from apps.webhooks import delivery, outbox, tasks
from apps.webhooks.models import (
    WebhookEndpoint,
    WebhookEvent,
    WebhookEventStatus,
)
from apps.webhooks.tests.builders import endpoint_for, match_event
from apps.webhooks.tests.receiver import FakeReceiver
from config.celery import app as celery_app

pytestmark = pytest.mark.django_db


@pytest.fixture
def queued(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """The row ids queued, in order; no task runs. Each message expires
    before the next run of the beat task."""
    ids: list[int] = []

    def apply_async(args: tuple[int], *, expires: int) -> None:
        assert expires == 55
        ids.extend(args)

    monkeypatch.setattr(tasks.deliver_event, "apply_async", apply_async)
    return ids


def _tried(event: WebhookEvent, *, due_in: timedelta = timedelta(0)) -> WebhookEvent:
    """``event`` after a failed try, due ``due_in`` from now."""
    WebhookEvent.objects.filter(pk=event.pk).update(
        attempts=1, next_attempt_at=timezone.now() + due_in
    )
    return event


def _age(event: WebhookEvent, age: timedelta) -> WebhookEvent:
    at = timezone.now() - age
    WebhookEvent.objects.filter(pk=event.pk).update(created_at=at, next_attempt_at=at)
    return event


def test_only_due_events_are_queued(queued: list[int]) -> None:
    due = _tried(match_event(), due_in=-timedelta(seconds=1))
    _tried(match_event(), due_in=timedelta(minutes=1))
    done = match_event()
    WebhookEvent.objects.filter(pk=done.pk).update(
        status=WebhookEventStatus.DELIVERED,
        attempts=1,
        next_attempt_at=None,
        finished_at=timezone.now(),
    )

    tasks.send_due_events()

    assert queued == [due.pk]


def test_a_new_event_has_its_own_message_and_is_queued_only_if_that_was_lost(
    queued: list[int],
) -> None:
    _age(match_event(), timedelta(seconds=110))
    lost = _age(match_event(), timedelta(seconds=130))

    tasks.send_due_events()

    assert queued == [lost.pk]


def test_a_resting_endpoints_events_wait(queued: list[int]) -> None:
    resting, rested = (_tried(match_event()) for _ in range(2))
    now = timezone.now()
    for event, until in [
        (resting, now + timedelta(minutes=1)),
        (rested, now - timedelta(seconds=1)),
    ]:
        WebhookEndpoint.objects.filter(pk=event.endpoint_id).update(resting_until=until)

    tasks.send_due_events()

    assert queued == [rested.pk]


def test_an_event_of_an_endpoint_that_is_off_is_queued_and_then_dropped(
    webhook_receiver: FakeReceiver,
) -> None:
    event = _tried(match_event())
    WebhookEndpoint.objects.update(disabled_at=timezone.now())

    tasks.send_due_events()

    assert not WebhookEvent.objects.filter(pk=event.pk).exists()
    assert webhook_receiver.requests == []


def test_endpoints_take_turns_and_none_fills_the_queue(queued: list[int]) -> None:
    """One partner's backlog, the oldest events there are, must not keep
    another partner's event out of a run."""
    busy = endpoint_for(approved_application())
    backlog = [
        _tried(match_event(busy), due_in=-timedelta(hours=2, minutes=-n))
        for n in range(4)
    ]
    other = _tried(match_event(), due_in=-timedelta(seconds=1))

    with override_settings(WEBHOOK_DISPATCH_PER_ENDPOINT=3):
        tasks.send_due_events()
    assert queued == [backlog[0].pk, other.pk, backlog[1].pk, backlog[2].pk]

    queued.clear()
    with override_settings(WEBHOOK_DISPATCH_TOTAL=2):
        tasks.send_due_events()
    assert queued == [backlog[0].pk, other.pk]


def test_events_past_the_send_window_expire_whatever_their_endpoint_does(
    queued: list[int], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(delivery, "EXPIRE_BATCH", 2)
    window = timedelta(hours=settings.WEBHOOK_SEND_WINDOW_HOURS)
    endpoint = endpoint_for(approved_application())
    WebhookEndpoint.objects.filter(pk=endpoint.pk).update(
        resting_until=timezone.now() + timedelta(minutes=20)
    )
    old = [_age(match_event(endpoint), window + timedelta(minutes=n)) for n in range(5)]
    young = _age(match_event(), window - timedelta(minutes=1))

    tasks.send_due_events()

    assert queued == [young.pk]
    for event in old:
        event.refresh_from_db()
        assert event.status == WebhookEventStatus.EXPIRED
        assert event.next_attempt_at is None
        assert event.finished_at is not None


def test_a_try_that_is_running_past_the_window_is_left_to_its_own_end(
    queued: list[int],
) -> None:
    event = _age(match_event(), timedelta(hours=settings.WEBHOOK_SEND_WINDOW_HOURS))
    _tried(event, due_in=timedelta(minutes=9))

    tasks.send_due_events()

    event.refresh_from_db()
    assert event.status == WebhookEventStatus.PENDING


def test_a_broker_error_stops_the_run_and_says_only_its_class(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    calls: list[Any] = []

    def down(args: tuple[int], *, expires: int) -> None:
        calls.append(args)
        raise OperationalError("redis://made-up-broker-marker")

    monkeypatch.setattr(tasks.deliver_event, "apply_async", down)
    for _ in range(3):
        _tried(match_event())

    with caplog.at_level(logging.DEBUG):
        tasks.send_due_events()

    assert len(calls) == 1
    assert [r.getMessage() for r in caplog.records if r.name == delivery.__name__] == [
        "Could not queue due webhook events (OperationalError)."
    ]
    assert "made-up-broker-marker" not in caplog.text
    assert WebhookEvent.objects.filter(status=WebhookEventStatus.PENDING).count() == 3


def test_an_event_lost_in_a_broker_outage_is_sent_later(
    monkeypatch: pytest.MonkeyPatch, webhook_receiver: FakeReceiver
) -> None:
    def down(*args: object) -> None:
        raise OperationalError

    event = match_event()
    with monkeypatch.context() as outage:
        outage.setattr(tasks.deliver_event, "delay", down)
        outbox._enqueue(event.pk)
    assert webhook_receiver.requests == []

    _age(event, timedelta(minutes=3))
    tasks.send_due_events()

    event.refresh_from_db()
    assert event.status == WebhookEventStatus.DELIVERED
    assert len(webhook_receiver.requests) == 1


def test_it_runs_each_minute_on_the_webhooks_queue() -> None:
    entry = settings.CELERY_BEAT_SCHEDULE["send-due-webhook-events"]

    assert entry["task"] == tasks.send_due_events.name
    assert entry["schedule"] == crontab()
    assert entry["options"] == {"expire_seconds": 55}
    route = celery_app.amqp.router.route({}, tasks.send_due_events.name)
    assert route["queue"].name == "webhooks"
    assert tasks.send_due_events.soft_time_limit is not None
    assert tasks.send_due_events.time_limit is not None
    assert tasks.send_due_events.soft_time_limit < tasks.send_due_events.time_limit


def test_finding_what_is_due_takes_the_same_queries_for_any_number(
    queued: list[int], django_assert_num_queries: Any
) -> None:
    for _ in range(3):
        _tried(match_event())
    with django_assert_num_queries(4):  # a savepoint, its end, and two reads
        tasks.send_due_events()
    for _ in range(5):
        _tried(match_event())
    with django_assert_num_queries(4):
        tasks.send_due_events()
