"""The email to the owner when OPEN turns an endpoint off (#87, ADR 0137).
Made-up data only."""

import logging
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest import mock

import pytest
from celery.exceptions import SoftTimeLimitExceeded
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core import mail
from django.db import DatabaseError
from django.db.models.signals import post_save
from pytest_django import DjangoCaptureOnCommitCallbacks

from apps.accounts.deletion import deleted_email
from apps.accounts.tests.factories import UserFactory
from apps.emails.models import QueuedEmail
from apps.emails.tests.hygiene import assert_clean_message, assert_clean_template
from apps.partners.models import PartnerApplication
from apps.webhooks import emails, tasks
from apps.webhooks.emails import ENDPOINT_DISABLED, render_disabled_email
from apps.webhooks.models import WebhookEndpoint, WebhookEvent
from apps.webhooks.tests.builders import failing_event, match_event
from apps.webhooks.tests.factories import URL_MARKER
from apps.webhooks.tests.receiver import FakeReceiver

pytestmark = pytest.mark.django_db

TEMPLATES = Path(settings.BASE_DIR) / "templates" / "webhooks" / "email"
NAME = "Made-up Secret Name App"
OWNER = "made-up-owner@example.org"
SECURITY_CONTACT = "made-up-security@example.org"


@pytest.fixture
def queued() -> Iterator[list[QueuedEmail]]:
    """Every QueuedEmail row created. A sent row is deleted."""
    rows: list[QueuedEmail] = []

    def record(sender: Any, instance: QueuedEmail, created: bool, **_: Any) -> None:
        if created:
            rows.append(instance)

    post_save.connect(record, sender=QueuedEmail, dispatch_uid="disabled-email-test")
    yield rows
    post_save.disconnect(sender=QueuedEmail, dispatch_uid="disabled-email-test")


@pytest.fixture
def event(webhook_receiver: FakeReceiver) -> WebhookEvent:
    """The event whose next try turns its endpoint off."""
    webhook_receiver.otherwise = 404
    event = failing_event()
    PartnerApplication.objects.filter(pk=event.endpoint.application_id).update(
        name=NAME,
        security_contact_email=SECURITY_CONTACT,
        user=UserFactory.create(email=OWNER),
    )
    return event


def _off() -> bool:
    return WebhookEndpoint.objects.get().is_off_by_open


def test_a_turn_off_sends_one_email_to_the_owner(
    queued: list[QueuedEmail],
    event: WebhookEvent,
    django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks,
) -> None:
    with django_capture_on_commit_callbacks(execute=True):
        tasks.deliver_event(event.pk)
        # Stored with the turn off, sent only after the commit.
        assert QueuedEmail.objects.count() == 1
        assert mail.outbox == []

    assert _off()
    (row,) = queued
    assert (row.to, row.template) == (OWNER, ENDPOINT_DISABLED)
    (sent,) = mail.outbox
    assert sent.to == [OWNER]


def test_the_email_names_the_endpoint_and_nothing_secret(
    queued: list[QueuedEmail], event: WebhookEvent
) -> None:
    tasks.deliver_event(event.pk)

    (row,) = queued
    for text in (row.subject, row.body, row.html):
        assert event.endpoint.public_code in text
    for body in (row.body, row.html):
        assert event.endpoint.application.client_id in body
    assert event.match is not None
    shown = f"{row.subject} {row.body} {row.html}"
    for marker in (
        URL_MARKER,
        "hooks.example.com",
        event.endpoint.secret,
        NAME,
        SECURITY_CONTACT,
        str(event.event_id),
        event.match.public_code,
    ):
        assert marker not in shown
    # The random codes can hold any three digits themselves.
    for code in (event.endpoint.public_code, event.endpoint.application.client_id):
        shown = shown.replace(code, "(code)")
    assert "404" not in shown


def test_a_later_failure_sends_no_second_email(
    queued: list[QueuedEmail], event: WebhookEvent
) -> None:
    waiting = match_event(event.endpoint)
    tasks.deliver_event(event.pk)

    tasks.deliver_event(waiting.pk)

    assert len(queued) == 1


def test_an_endpoint_that_stays_on_sends_none(
    queued: list[QueuedEmail], event: WebhookEvent
) -> None:
    WebhookEndpoint.objects.update(failing_since=None)

    tasks.deliver_event(event.pk)

    assert not _off()
    assert queued == []


@pytest.mark.parametrize("owner", ["missing", "inactive", "deleted"])
def test_an_owner_who_cannot_read_it_gets_none(
    owner: str,
    queued: list[QueuedEmail],
    event: WebhookEvent,
    caplog: pytest.LogCaptureFixture,
) -> None:
    accounts = get_user_model().objects.filter(email=OWNER)
    match owner:
        case "missing":
            PartnerApplication.objects.update(user=None)
        case "inactive":
            accounts.update(is_active=False)
        case _:
            accounts.update(email=deleted_email())

    tasks.deliver_event(event.pk)

    assert _off()
    assert queued == []
    assert not [r for r in caplog.records if r.name == emails.__name__]


@pytest.mark.parametrize("error", [RuntimeError, DatabaseError])
@pytest.mark.parametrize("step", ["render_email", "queue_email"])
def test_an_email_that_cannot_be_stored_leaves_the_endpoint_off(
    step: str,
    error: type[Exception],
    queued: list[QueuedEmail],
    event: WebhookEvent,
    caplog: pytest.LogCaptureFixture,
) -> None:
    detail = "made-up detail that must not be logged"
    with (
        mock.patch.object(emails, step, side_effect=error(detail)),
        caplog.at_level(logging.ERROR, logger=emails.__name__),
    ):
        tasks.deliver_event(event.pk)

    assert _off()
    assert queued == []
    (record,) = [r for r in caplog.records if r.name == emails.__name__]
    assert record.getMessage() == (
        "Could not queue the turn off email for webhook endpoint"
        f" {event.endpoint_id} ({error.__name__})."
    )
    assert detail not in caplog.text
    assert OWNER not in caplog.text


def test_a_database_error_in_the_email_does_not_break_the_record(
    event: WebhookEvent,
) -> None:
    """A failed statement ends a transaction unless a savepoint holds it."""

    def broken(*args: object, **kwargs: object) -> None:
        QueuedEmail.objects.extra(where=["no_such_column = 1"]).first()

    with mock.patch.object(emails, "queue_email", broken):
        tasks.deliver_event(event.pk)

    assert _off()


def test_the_tasks_time_limit_is_not_swallowed(event: WebhookEvent) -> None:
    """The whole record is undone then, and the event is tried again."""
    with (
        mock.patch.object(emails, "queue_email", side_effect=SoftTimeLimitExceeded),
        pytest.raises(SoftTimeLimitExceeded),
    ):
        tasks.deliver_event(event.pk)

    assert not _off()


def test_the_rendered_email_is_clean_and_says_what_to_do() -> None:
    message = render_disabled_email(
        OWNER,
        client_id="made-up-client-id",
        endpoint_code="W-476B-Y0QJ",
        at=datetime(2026, 12, 13, 9, 30, tzinfo=UTC),
    )

    assert_clean_message(message)
    assert message.subject == "OPEN turned off your webhook endpoint W-476B-Y0QJ"
    html = str(message.alternatives[0][0])
    for body in (str(message.body), html):
        assert "made-up-client-id" in body
        assert "13 December 2026 at 09:30 UTC" in body
        assert "active" in body
        assert "http://" not in body
    assert "https://" not in str(message.body)
    assert "href" not in html


def test_the_templates_are_clean() -> None:
    files = sorted(TEMPLATES.glob("endpoint_disabled_*"))
    assert len(files) == 3
    for path in files:
        assert_clean_template(path)
