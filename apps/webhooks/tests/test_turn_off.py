"""Turning off an endpoint that keeps failing (#87, ADR 0137): since when
it fails, and when OPEN turns it off. Made-up data only."""

import json
import logging
from datetime import datetime, timedelta

import pytest
from django.conf import settings
from django.db import DatabaseError, connection
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.audit.models import AuditAction, AuditEvent
from apps.outbound_http.client import (
    DestinationRefused,
    FailureReason,
    OutboundRequestFailed,
    RefusalReason,
)
from apps.partners.models import PartnerApplication
from apps.webhooks import services, tasks
from apps.webhooks.models import WebhookEndpoint, WebhookEvent, WebhookEventStatus
from apps.webhooks.tests.builders import (
    failing_event,
    lost_events,
    make_due,
    match_event,
)
from apps.webhooks.tests.factories import URL_MARKER
from apps.webhooks.tests.receiver import Answer, FakeReceiver
from apps.webhooks.tests.resolver import uncounted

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


# When OPEN turns an endpoint off


def _turned_off() -> bool:
    """Whether OPEN turned the endpoint off, with exactly one record of it."""
    endpoint = _stored()
    recorded = AuditEvent.objects.filter(action=AuditAction.WEBHOOK_DISABLE).count()
    assert recorded == int(endpoint.is_off_by_open)
    return endpoint.is_off_by_open


@pytest.mark.parametrize("answer", FAILURES, ids=repr)
def test_three_days_of_failures_turn_an_endpoint_off(
    answer: Answer, webhook_receiver: FakeReceiver
) -> None:
    """Whatever the failures were, so an endpoint that answers but refuses
    everything is turned off too."""
    webhook_receiver.answers = [answer]
    event = failing_event(lost=settings.WEBHOOK_DISABLE_AFTER_FAILED_EVENTS)
    before = timezone.now()

    tasks.deliver_event(event.pk)

    assert _turned_off()
    disabled_at = _stored().disabled_at
    assert disabled_at is not None
    assert before <= disabled_at <= timezone.now()


@pytest.mark.parametrize("answer", [404, ValueError("made up")])
def test_the_event_this_try_ended_counts(
    answer: Answer, webhook_receiver: FakeReceiver
) -> None:
    webhook_receiver.answers = [answer]

    tasks.deliver_event(failing_event(lost=4).pk)

    assert _turned_off()


def test_an_event_that_will_be_tried_again_does_not_count(
    webhook_receiver: FakeReceiver,
) -> None:
    webhook_receiver.answers = [500]

    tasks.deliver_event(failing_event(lost=4).pk)

    assert not _turned_off()


@pytest.mark.parametrize(("minutes", "off"), [(-1, False), (1, True)])
def test_the_failures_must_last_the_whole_time(
    minutes: int, off: bool, webhook_receiver: FakeReceiver
) -> None:
    """A short outage never turns an endpoint off, however many events it
    cost."""
    webhook_receiver.answers = [404]
    hours = settings.WEBHOOK_DISABLE_AFTER_HOURS + minutes / 60

    tasks.deliver_event(failing_event(hours=hours, lost=20).pk)

    assert _turned_off() is off


@pytest.mark.parametrize(("lost", "off"), [(1, False), (2, True)])
def test_the_number_of_lost_events_is_a_setting(
    lost: int, off: bool, webhook_receiver: FakeReceiver
) -> None:
    webhook_receiver.answers = [404]
    event = failing_event(lost=lost)

    with override_settings(WEBHOOK_DISABLE_AFTER_FAILED_EVENTS=3):
        tasks.deliver_event(event.pk)

    assert _turned_off() is off


def test_one_lost_event_fewer_keeps_it_on(webhook_receiver: FakeReceiver) -> None:
    webhook_receiver.answers = [404]

    tasks.deliver_event(failing_event(lost=3).pk)

    assert not _turned_off()


@pytest.mark.parametrize(
    ("status", "attempts", "off"),
    [
        (WebhookEventStatus.FAILED, 8, True),
        (WebhookEventStatus.EXPIRED, 3, True),
        # OPEN was down, so it never tried.
        (WebhookEventStatus.EXPIRED, 0, False),
        (WebhookEventStatus.DELIVERED, 2, False),
    ],
)
def test_only_events_open_tried_and_lost_count(
    status: WebhookEventStatus,
    attempts: int,
    off: bool,
    webhook_receiver: FakeReceiver,
) -> None:
    webhook_receiver.answers = [404]
    event = failing_event(lost=0)
    lost_events(event.endpoint, 10, status=status, attempts=attempts)

    tasks.deliver_event(event.pk)

    assert _turned_off() is off


def test_events_lost_before_the_failures_began_do_not_count(
    webhook_receiver: FakeReceiver,
) -> None:
    webhook_receiver.answers = [404]
    event = failing_event(hours=73, lost=0)
    lost_events(event.endpoint, 10, ended_ago=timedelta(hours=74))

    tasks.deliver_event(event.pk)

    assert not _turned_off()


def test_another_endpoints_lost_events_do_not_count(
    webhook_receiver: FakeReceiver,
) -> None:
    webhook_receiver.answers = [404]
    event = failing_event(lost=0)
    other = match_event()
    lost_events(other.endpoint, 10)

    tasks.deliver_event(event.pk)

    assert not WebhookEndpoint.objects.filter(disabled_at__isnull=False).exists()


def test_a_2xx_in_between_starts_the_time_again(
    webhook_receiver: FakeReceiver,
) -> None:
    """One bad event among good ones never turns an endpoint off."""
    webhook_receiver.answers = [200, 404]
    first = failing_event(lost=10)
    tasks.deliver_event(first.pk)

    tasks.deliver_event(match_event(first.endpoint).pk)

    assert not _turned_off()


def test_a_2xx_itself_turns_nothing_off(webhook_receiver: FakeReceiver) -> None:
    tasks.deliver_event(failing_event(lost=10).pk)

    assert not _turned_off()


def test_an_application_that_lost_its_approval_is_left_alone(
    webhook_receiver: FakeReceiver,
) -> None:
    """Its owner can do nothing about its endpoints."""
    event = failing_event(lost=10)

    def during() -> Answer:
        PartnerApplication.objects.update(suspended_at=timezone.now())
        return 404

    webhook_receiver.answers = [during]
    tasks.deliver_event(event.pk)

    assert not _turned_off()


def test_a_usual_failure_asks_nothing_more_of_the_database(
    webhook_receiver: FakeReceiver,
) -> None:
    """The lost events are counted only once the time has passed."""

    def queries(hours: float) -> list[str]:
        event = failing_event(hours=hours, lost=0)
        webhook_receiver.answers = [404]
        with CaptureQueriesContext(connection) as captured:
            tasks.deliver_event(event.pk)
        return [query["sql"] for query in captured if "COUNT(" in query["sql"]]

    assert queries(71) == []
    assert len(queries(73)) == 1


# What a turn off leaves


def test_a_turn_off_records_one_event_by_nobody(
    webhook_receiver: FakeReceiver,
) -> None:
    webhook_receiver.answers = [404]
    event = failing_event(lost=6)
    since = _stored().failing_since
    assert since is not None

    tasks.deliver_event(event.pk)

    recorded = AuditEvent.objects.get()
    assert recorded.action == AuditAction.WEBHOOK_DISABLE
    assert recorded.actor_user_id is None
    assert recorded.actor_application_id is None
    assert recorded.target_object_id == str(event.endpoint_id)
    assert recorded.before == {"events": event.endpoint.events, "active": True}
    assert recorded.after is not None
    stored_since = datetime.fromisoformat(recorded.after.pop("failing_since"))
    assert abs(stored_since - since) < timedelta(milliseconds=1)
    assert recorded.after == {
        "events": event.endpoint.events,
        "active": False,
        "rule": "failing",
        "failed_events": 7,
    }


def test_nothing_is_sent_while_it_is_off(webhook_receiver: FakeReceiver) -> None:
    webhook_receiver.answers = [404]
    event = failing_event()
    waiting = match_event(event.endpoint)
    tasks.deliver_event(event.pk)
    assert _turned_off()
    assert len(webhook_receiver.requests) == 1

    tasks.deliver_event(waiting.pk)

    assert len(webhook_receiver.requests) == 1
    assert not WebhookEvent.objects.filter(pk=waiting.pk).exists()


def test_one_more_failure_after_turning_it_on_keeps_it_on(
    webhook_receiver: FakeReceiver,
) -> None:
    webhook_receiver.otherwise = 404
    event = failing_event()
    tasks.deliver_event(event.pk)
    assert _turned_off()

    services.update_endpoint(
        event.endpoint.application,
        event.endpoint.public_code,
        active=True,
        before_lookup=uncounted,
    )
    tasks.deliver_event(match_event(event.endpoint).pk)

    endpoint = _stored()
    assert endpoint.is_active
    assert endpoint.failing_since is not None
    assert timezone.now() - endpoint.failing_since < timedelta(minutes=1)


def test_a_turn_off_that_cannot_be_recorded_changes_nothing(
    webhook_receiver: FakeReceiver, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(**kwargs: object) -> None:
        raise DatabaseError("made up")

    monkeypatch.setattr(services, "record_event", fail)
    webhook_receiver.answers = [404]
    event = failing_event()

    with pytest.raises(DatabaseError, match="made up"):
        tasks.deliver_event(event.pk)

    assert _stored().is_active
    event.refresh_from_db()
    assert event.status == WebhookEventStatus.PENDING


def test_a_turn_off_is_logged_and_shows_no_url_or_secret(
    webhook_receiver: FakeReceiver, caplog: pytest.LogCaptureFixture
) -> None:
    webhook_receiver.answers = [404]
    event = failing_event()
    caplog.set_level(logging.DEBUG)

    tasks.deliver_event(event.pk)

    assert (
        f"Webhook event {event.pk} try 1: OPEN turned its endpoint off." in caplog.text
    )
    recorded = AuditEvent.objects.values("before", "after", "reason")
    kept = json.dumps(list(recorded)) + caplog.text
    for marker in (URL_MARKER, "hooks.example.com", event.endpoint.secret):
        assert marker not in kept
