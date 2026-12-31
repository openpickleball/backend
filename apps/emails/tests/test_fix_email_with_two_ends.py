"""An email counts with one end, and one that the sweep deleted always counts (#811).

The sweep may delete an old row while its send runs, and it may fail after it
deleted rows. Made-up data only."""

from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import pytest
from anymail.exceptions import AnymailRecipientsRefused
from celery.exceptions import SoftTimeLimitExceeded
from django.core import mail
from django.utils import timezone
from kombu.exceptions import OperationalError

from apps.emails import tasks
from apps.emails.models import QueuedEmail
from apps.emails.services import build_message
from apps.emails.tasks import send_queued_email, sweep_queued_emails
from apps.emails.tests import backends
from config import delivery_counts

pytestmark = pytest.mark.django_db

# 2026-03-09 11:20 UTC
NOW = 1_773_055_200.0
TODAY = 1_773_014_400
MARK = "ticks"


@pytest.fixture(autouse=True)
def _scripted(monkeypatch: pytest.MonkeyPatch, settings: Any) -> Iterator[None]:
    settings.EMAIL_BACKEND = backends.PATH
    monkeypatch.setattr(delivery_counts, "_time", lambda: NOW)
    backends.reset()
    yield
    backends.reset()


def _row(age: timedelta) -> QueuedEmail:
    row = QueuedEmail.objects.create(
        template="account/email/password_reset_key",
        from_email="OPEN <noreply@example.org>",
        to="robin.quillfeather@example.org",
        subject="Made up",
        body="Made up",
    )
    QueuedEmail.objects.filter(pk=row.pk).update(created_at=timezone.now() - age)
    return row


def _ends() -> tuple[dict[str, int], dict[str, int]]:
    """The counts of the 5 minutes and of the day, without the marks."""
    [window], _ = delivery_counts.read_counts([NOW])
    day = delivery_counts.read_day(TODAY)
    window.pop(MARK, None)
    day.pop(MARK, None)
    return window, day


@pytest.mark.parametrize("refused", [False, True])
def test_an_email_swept_while_its_send_runs_counts_once(
    monkeypatch: pytest.MonkeyPatch, refused: bool
) -> None:
    row = _row(timedelta(days=4))
    if refused:
        backends.reset(AnymailRecipientsRefused("made up"))

    def swept_first(queued: QueuedEmail) -> Any:
        message = build_message(queued)
        assert sweep_queued_emails()["deleted"] == 1
        return message

    monkeypatch.setattr(tasks, "build_message", swept_first)

    send_queued_email.run(row.pk)

    # The send itself is what it was.
    assert backends.ScriptedBackend.calls == 1
    assert len(mail.outbox) == (not refused)
    assert _ends() == ({"email:failed": 1}, {"account:failed": 1})


@pytest.mark.parametrize("error", [OperationalError, SoftTimeLimitExceeded])
def test_deleted_emails_count_when_queuing_the_others_fails(
    monkeypatch: pytest.MonkeyPatch, error: type[Exception]
) -> None:
    _row(timedelta(days=4))
    stuck = _row(timedelta(hours=2))

    def delay(pk: int) -> None:
        raise error("made up")

    monkeypatch.setattr(send_queued_email, "delay", delay)

    with pytest.raises(error, match="made up"):
        sweep_queued_emails()

    assert list(QueuedEmail.objects.values_list("pk", flat=True)) == [stuck.pk]
    assert _ends() == ({"email:failed": 1}, {"account:failed": 1})
