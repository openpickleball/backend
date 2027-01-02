"""The email to a player when an AI assistant connects to their Account
(issue #944, ADR 0191).

One for each sign-in, from the code's exchange, never for a refresh. It
names the assistant and how to remove it, and holds nothing secret. Made-up
data only.
"""

import logging
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest import mock

import pytest
from allauth.account.models import EmailAddress
from django.conf import settings
from django.db.models.signals import post_save
from django.utils import timezone

from apps.accounts.email_change import security_contact
from apps.accounts.tests.factories import UserFactory
from apps.emails.models import QueuedEmail
from apps.emails.rendering import utc_minute
from apps.emails.tests.hygiene import assert_clean_message, assert_clean_template
from apps.partners.emails import (
    ASSISTANT_CONNECTED,
    render_assistant_connected_email,
    send_assistant_connected_email,
)
from apps.partners.models import PartnerApplication
from apps.partners.tests.assistant_flow import (
    Grant,
    exchange,
    refresh,
    stored_code,
)
from apps.partners.tests.factories import (
    LINKING_REDIRECT_URI,
    LINKING_SECRET,
    assistant_application,
    linking_application,
)

pytestmark = pytest.mark.django_db

TEMPLATES = Path(settings.BASE_DIR) / "templates" / "partners" / "email"
PAGE = f"{settings.FRONTEND_URL}/profile/connected-apps"
Capture = Callable[..., Any]


@pytest.fixture
def queued() -> Iterator[list[QueuedEmail]]:
    """Every row created: the eager send task deletes a sent one."""
    rows: list[QueuedEmail] = []

    def record(sender: Any, instance: QueuedEmail, created: bool, **_: Any) -> None:
        if created:
            rows.append(instance)

    post_save.connect(record, sender=QueuedEmail, dispatch_uid="connected-email-test")
    yield rows
    post_save.disconnect(sender=QueuedEmail, dispatch_uid="connected-email-test")


@pytest.fixture
def assistant() -> PartnerApplication:
    return assistant_application(name="Made-up  Assistant\n& Co")


def _verified() -> Any:
    account = UserFactory.create()
    EmailAddress.objects.update_or_create(
        user=account, email=account.email, defaults={"verified": True, "primary": True}
    )
    return account


def test_each_exchange_sends_one_and_a_refresh_sends_none(
    queued: list[QueuedEmail],
    assistant: PartnerApplication,
    django_capture_on_commit_callbacks: Capture,
) -> None:
    account = _verified()
    for sent in (1, 2):
        code, verifier = stored_code(assistant, account=account)
        with django_capture_on_commit_callbacks(execute=True):
            issued = exchange(assistant, code, verifier)
        assert issued.status_code == 200, issued.content
        assert len(queued) == sent

    with django_capture_on_commit_callbacks(execute=True):
        renewed = refresh(assistant, issued.json()["refresh_token"])

    assert renewed.status_code == 200, renewed.content
    assert len(queued) == 2
    assert {(row.to, row.template) for row in queued} == {
        (account.email, ASSISTANT_CONNECTED)
    }


def test_it_says_who_connected_when_it_ends_and_how_to_remove_it(
    queued: list[QueuedEmail],
    assistant: PartnerApplication,
    django_capture_on_commit_callbacks: Capture,
) -> None:
    account = _verified()
    code, verifier = stored_code(assistant, account=account)
    allowed = timezone.now() - timedelta(seconds=30)
    Grant.objects.filter(code=code).update(created=allowed)
    before = timezone.now()

    with django_capture_on_commit_callbacks(execute=True):
        tokens = exchange(assistant, code, verifier).json()

    [row] = queued
    end = (allowed + timedelta(days=90)).astimezone(UTC)
    for body, name in (
        (row.body, "Made-up Assistant & Co"),
        (row.html, "Made-up Assistant &amp; Co"),
    ):
        assert name in body
        assert utc_minute(before) in body or utc_minute(timezone.now()) in body
        assert f"{end.day} {end:%B %Y}" in body
        assert PAGE in body
        assert security_contact() in body
        assert "change your password" in body
    assert "Made-up" not in row.subject
    everything = f"{row.subject} {row.body} {row.html}"
    for secret in (
        assistant.client_id,
        LINKING_REDIRECT_URI,
        LINKING_SECRET,
        code,
        tokens["access_token"],
        tokens["refresh_token"],
        "127.0.0.1",
        account.email,
    ):
        assert secret not in everything


def test_a_platform_sends_none(
    queued: list[QueuedEmail], django_capture_on_commit_callbacks: Capture
) -> None:
    application = linking_application()
    code, verifier = stored_code(application, "profile:read", account=_verified())

    with django_capture_on_commit_callbacks(execute=True):
        issued = exchange(application, code, verifier, client_secret=LINKING_SECRET)

    assert issued.status_code == 200, issued.content
    assert queued == []


def test_a_refused_exchange_sends_none(
    queued: list[QueuedEmail],
    assistant: PartnerApplication,
    django_capture_on_commit_callbacks: Capture,
    settings: Any,
) -> None:
    settings.OAUTH_ASSISTANT_THROTTLE_PER_MINUTE = 0
    code, verifier = stored_code(assistant, account=_verified())

    with django_capture_on_commit_callbacks(execute=True) as callbacks:
        assert exchange(assistant, code, verifier).status_code == 429

    assert callbacks == []
    assert queued == []


@pytest.mark.parametrize("state", ["inactive", "unverified", "gone"])
def test_who_gets_none(
    state: str, queued: list[QueuedEmail], assistant: PartnerApplication
) -> None:
    account = _verified()
    pk = account.pk
    if state == "inactive":
        account.is_active = False
        account.save()
    elif state == "unverified":
        EmailAddress.objects.filter(user=account).update(verified=False)
    else:
        pk = 0

    send_assistant_connected_email(assistant.pk, pk, timezone.now(), timezone.now())

    assert queued == []


def test_a_failure_is_logged_by_class_and_never_fails_the_exchange(
    assistant: PartnerApplication,
    django_capture_on_commit_callbacks: Capture,
    caplog: pytest.LogCaptureFixture,
) -> None:
    detail = "made-up detail that must not be logged"
    account = _verified()
    code, verifier = stored_code(assistant, account=account)
    with (
        mock.patch(
            "apps.partners.emails.queue_email", side_effect=RuntimeError(detail)
        ),
        caplog.at_level(logging.ERROR, logger="apps.partners.emails"),
        django_capture_on_commit_callbacks(execute=True),
    ):
        issued = exchange(assistant, code, verifier)

    assert issued.status_code == 200
    [record] = caplog.records
    message = record.getMessage()
    assert "RuntimeError" in message
    for private in (detail, account.email, assistant.client_id, assistant.name):
        assert private not in message


def test_the_email_is_clean() -> None:
    message = render_assistant_connected_email(
        "player@example.org",
        name="Made-up <b>Assistant</b>",
        at=datetime(2027, 1, 2, 9, 30, tzinfo=UTC),
        ends_at=datetime(2027, 4, 2, 9, 29, tzinfo=UTC),
    )

    assert "2 January 2027 at 09:30 UTC" in message.body
    assert "2 April 2027" in message.body
    assert "<b>" not in str(message.alternatives[0][0])
    plain = render_assistant_connected_email(
        "player@example.org",
        name="Made-up Assistant",
        at=datetime(2027, 1, 2, 9, 30, tzinfo=UTC),
        ends_at=datetime(2027, 4, 2, 9, 29, tzinfo=UTC),
    )
    assert_clean_message(plain)


def test_the_templates_are_clean() -> None:
    files = sorted(TEMPLATES.glob("assistant_connected_*"))
    assert len(files) == 3
    for path in files:
        assert_clean_template(path)
