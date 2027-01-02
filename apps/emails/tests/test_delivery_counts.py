"""The send task and the sweep count what became of each email (#811, ADR
0165). Counting never repeats, stops, or holds up a send. Made-up data only."""

from collections.abc import Iterator
from datetime import timedelta
from typing import Any
from unittest import mock

import pytest
from anymail.exceptions import AnymailAPIError, AnymailRecipientsRefused
from celery.exceptions import Retry, SoftTimeLimitExceeded
from django.core import mail
from django.db import connection
from django.utils import timezone

from apps.emails import tasks
from apps.emails.models import QueuedEmail
from apps.emails.tasks import (
    EmailSendFailed,
    EmailSendRetry,
    send_queued_email,
    sweep_queued_emails,
)
from apps.emails.tests import backends
from config import counters, delivery_counts, service_calls
from config.delivery_counts import EmailEnd, EmailGroup
from config.tests.broken_valkey import FAULTS, Fault, broken_valkey
from config.tests.counter_store import CounterStore

pytestmark = pytest.mark.django_db

# 2026-03-09 11:20 UTC
NOW = 1_773_055_200.0
TODAY = 1_773_014_400
TO = "robin.quillfeather@example.org"


@pytest.fixture(autouse=True)
def _scripted(monkeypatch: pytest.MonkeyPatch, settings: Any) -> Iterator[None]:
    settings.EMAIL_BACKEND = backends.PATH
    monkeypatch.setitem(send_queued_email.app.conf, "task_eager_propagates", False)
    monkeypatch.setattr(tasks, "retry_countdown", lambda retries: 0.0)
    monkeypatch.setattr(delivery_counts, "_time", lambda: NOW)
    # The call to the provider counts too, in a write of its own.
    monkeypatch.setattr(service_calls, "is_on", lambda service: True)
    backends.reset()
    yield
    backends.reset()


def _row(
    template: str = "account/email/password_reset_key", age: timedelta | None = None
) -> QueuedEmail:
    row = QueuedEmail.objects.create(
        template=template,
        from_email="OPEN <noreply@example.org>",
        to=TO,
        subject="Made up",
        body="Made up",
    )
    if age is not None:
        QueuedEmail.objects.filter(pk=row.pk).update(created_at=timezone.now() - age)
    return row


def _counted() -> tuple[dict[str, int], dict[str, int]]:
    """The totals, and the counts of the day by group."""
    [found], _ = delivery_counts.read_counts([NOW])
    return found, delivery_counts.read_day(TODAY)


def _server_error() -> AnymailAPIError:
    error = AnymailAPIError("made up")
    error.status_code = 503
    return error


def test_a_sent_email_is_counted_with_the_time_since_it_was_queued() -> None:
    send_queued_email.delay(_row(age=timedelta(seconds=40)).pk)

    assert _counted() == (
        {"email:sent": 1, "email_wait:to_60000ms": 1},
        {"account:sent": 1},
    )


def test_a_retry_and_the_send_after_it_are_both_counted() -> None:
    backends.reset(_server_error())

    send_queued_email.delay(_row("matches/email/hold_notice").pk)

    totals, groups = _counted()
    assert totals == {
        "email:retried": 1,
        "email:sent": 1,
        "email_wait:to_5000ms": 1,
    }
    assert groups == {"match:retried": 1, "match:sent": 1}


def test_an_email_that_open_gives_up_has_failed() -> None:
    backends.reset(AnymailRecipientsRefused("made up"))

    send_queued_email.delay(_row("clubs/email/club_invite").pk)

    assert _counted() == ({"email:failed": 1}, {"organizer:failed": 1})
    assert not QueuedEmail.objects.exists()


def test_the_last_retry_has_failed() -> None:
    backends.reset(*[_server_error() for _ in range(tasks.MAX_RETRIES + 1)])

    send_queued_email.delay(_row().pk)

    totals, _ = _counted()
    assert totals == {"email:retried": tasks.MAX_RETRIES, "email:failed": 1}


@pytest.mark.parametrize("error", [ValueError, SoftTimeLimitExceeded])
def test_an_email_kept_for_the_sweep_is_tried_again(error: type[Exception]) -> None:
    backends.reset(error("made up"))

    with pytest.raises(EmailSendFailed):
        send_queued_email.delay(_row().pk).get()

    assert _counted() == ({"email:retried": 1}, {"account:retried": 1})


def test_a_run_without_a_row_counts_nothing(counter_store: CounterStore) -> None:
    held = _row()
    QueuedEmail.objects.update(last_attempt_at=timezone.now())

    send_queued_email.delay(held.pk)
    send_queued_email.delay(held.pk + 1)

    assert counter_store.written == []


# The sweep


def test_the_sweep_counts_the_emails_it_deletes_as_failed_by_group() -> None:
    for template in ("account/email/a", "accounts/email/b", "matches/email/c"):
        _row(template, age=timedelta(days=4))
    _row(age=timedelta(minutes=5))

    assert sweep_queued_emails.delay().get() == {"deleted": 3, "requeued": 0}

    assert _counted() == (
        {"email:failed": 3, "ticks": 1},
        {"account:failed": 2, "match:failed": 1, "ticks": 1},
    )


def test_od23_a_sweep_that_deletes_nothing_marks_the_time() -> None:
    sweep_queued_emails.delay()

    assert _counted() == ({"ticks": 1}, {"ticks": 1})


def test_the_sweep_counts_after_it_queued_the_stuck_emails(
    monkeypatch: pytest.MonkeyPatch, counter_store: CounterStore
) -> None:
    _row(age=timedelta(days=4))
    stuck = _row(age=timedelta(hours=2))
    seen: list[int] = []

    def delay(pk: int) -> None:
        assert counter_store.written == []
        seen.append(pk)

    with mock.patch.object(send_queued_email, "delay", delay):
        assert sweep_queued_emails() == {"deleted": 1, "requeued": 1}

    assert seen == [stuck.pk]
    assert counter_store.written


# Counting never changes what happens to an email

# What the provider does, how often it is asked, and whether the row stays.
BRANCHES: list[Any] = [
    pytest.param(None, 1, False, id="sent"),
    pytest.param(_server_error, 2, False, id="retried"),
    pytest.param(lambda: AnymailRecipientsRefused("x"), 1, False, id="given up"),
    pytest.param(lambda: ValueError("x"), 1, True, id="kept"),
    pytest.param(SoftTimeLimitExceeded, 1, True, id="kept at the limit"),
]


def _script(error: Any) -> None:
    backends.reset(*([] if error is None else [error()]))


def _run(row: QueuedEmail, stays: bool) -> None:
    result = send_queued_email.delay(row.pk)
    if stays:
        with pytest.raises(EmailSendFailed):
            result.get()
    else:
        assert result.get() is None


@pytest.mark.parametrize("fault", FAULTS)
@pytest.mark.parametrize(("error", "calls", "stays"), BRANCHES)
def test_od18_a_broken_valkey_never_repeats_stops_or_holds_up_a_send(
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    fault: Fault,
    error: Any,
    calls: int,
    stays: bool,
) -> None:
    row = _row()
    _script(error)

    with broken_valkey(fault, settings, monkeypatch) as gave_up:
        _run(row, stays)
        assert backends.ScriptedBackend.calls == calls
        assert QueuedEmail.objects.exists() is stays
        # A second message for the row sends nothing.
        send_queued_email.delay(row.pk)

    assert backends.ScriptedBackend.calls == calls
    assert len(mail.outbox) == (error in (None, _server_error))
    # The two writes of a run, and those of its retry, wait once together, for at
    # most ``counters.WAIT_SECONDS``. Each later one was paused.
    assert len(gave_up) == 1


@pytest.mark.parametrize("wrong", [SoftTimeLimitExceeded, RuntimeError])
@pytest.mark.parametrize(("error", "calls", "stays"), BRANCHES)
def test_od18_an_error_while_counting_changes_nothing(
    monkeypatch: pytest.MonkeyPatch,
    wrong: type[Exception],
    error: Any,
    calls: int,
    stays: bool,
) -> None:
    """Above all a soft time limit, which may come at any moment."""

    def write(*args: Any, **kwargs: Any) -> None:
        raise wrong

    row = _row()
    _script(error)
    monkeypatch.setattr(counters, "write", write)

    _run(row, stays)

    assert backends.ScriptedBackend.calls == calls
    assert QueuedEmail.objects.exists() is stays


@pytest.mark.parametrize("fault", FAULTS)
def test_a_broken_valkey_asks_for_the_retry_once_with_its_countdown(
    settings: Any, monkeypatch: pytest.MonkeyPatch, fault: Fault
) -> None:
    row = _row()
    _script(_server_error)
    monkeypatch.setattr(tasks, "retry_countdown", lambda retries: 42.0)
    retry = mock.Mock(return_value=Retry())
    monkeypatch.setattr(send_queued_email, "retry", retry)

    with broken_valkey(fault, settings, monkeypatch), pytest.raises(Retry):
        send_queued_email.run(row.pk)

    [call] = retry.call_args_list
    assert call.kwargs["countdown"] == 42.0
    assert isinstance(call.kwargs["exc"], EmailSendRetry)
    row.refresh_from_db()
    assert row.last_attempt_at is not None
    due = row.last_attempt_at + tasks.LEASE - timezone.now()
    assert timedelta(seconds=30) < due <= timedelta(seconds=42)


@pytest.mark.parametrize("fault", FAULTS)
def test_a_broken_valkey_does_not_stop_the_sweep(
    settings: Any, monkeypatch: pytest.MonkeyPatch, fault: Fault
) -> None:
    for template in ("account/email/a", "matches/email/b", "clubs/email/c"):
        _row(template, age=timedelta(days=4))

    with broken_valkey(fault, settings, monkeypatch) as gave_up:
        assert sweep_queued_emails() == {"deleted": 3, "requeued": 0}

    assert not QueuedEmail.objects.exists()
    # One write waited, for at most ``counters.WAIT_SECONDS``, and each later one
    # of the run was paused.
    assert len(gave_up) == 1


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(("error", "calls", "stays"), BRANCHES)
def test_an_email_is_counted_after_its_outcome_is_stored(
    monkeypatch: pytest.MonkeyPatch, error: Any, calls: int, stays: bool
) -> None:
    """Outside any transaction, so a worker that dies while counting has lost no
    more than a count."""
    seen: list[tuple[EmailEnd, int, bool]] = []

    def count(end: EmailEnd, group: EmailGroup, **kwargs: Any) -> None:
        assert not connection.in_atomic_block
        rows = QueuedEmail.objects.all()
        # A released row is due again at once here, and a held one is not.
        held = rows.filter(last_attempt_at__gt=timezone.now() - tasks.LEASE)
        seen.append((end, rows.count(), held.exists()))

    row = _row()
    _script(error)
    monkeypatch.setattr(delivery_counts, "count_email", count)

    send_queued_email.delay(row.pk)

    if stays:
        assert seen == [(EmailEnd.RETRIED, 1, True)]
    elif calls == 2:
        assert seen == [(EmailEnd.RETRIED, 1, False), (EmailEnd.SENT, 0, False)]
    else:
        end = EmailEnd.SENT if error is None else EmailEnd.FAILED
        assert seen == [(end, 0, False)]
