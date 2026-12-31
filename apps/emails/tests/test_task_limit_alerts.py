"""The send task looks at the provider's limits last, so an alert never changes
what happens to an email (#955).

The real anymail backend runs, and only its HTTP session is replaced. Made-up
addresses and keys only.
"""

import json
import logging
from datetime import timedelta
from typing import Any
from unittest import mock

import pytest
import requests
import sentry_sdk
from celery.exceptions import Retry, SoftTimeLimitExceeded
from django.utils import timezone

from apps.emails import provider_limits, tasks
from apps.emails.models import QueuedEmail
from apps.emails.tasks import EmailSendFailed, EmailSendRetry, send_queued_email
from config import delivery_counts
from config.tests.broken_valkey import FAULTS, Fault, broken_valkey
from config.tests.sentry_client import everything_sent, items

pytestmark = pytest.mark.django_db

TO = "robin.quillfeather@example.org"
SUBJECT = "Made up subject zq7"
BODY = "Made up body zq8"
TEMPLATE = "account/email/password_reset_key"


def _answer(
    status: int = 200, name: str | None = None, used: str | None = None
) -> requests.Response:
    body = {"id": "made-up"} if name is None else {"name": name, "message": TO}
    response = requests.Response()
    response.status_code = status
    response.reason = "Made up"
    response._content = json.dumps(body).encode()
    if used is not None:
        response.headers["x-resend-monthly-quota"] = used
    return response


class _Resend:
    """Answers each request with the next step of ``script``, or with ``always``."""

    def __init__(self) -> None:
        self.script: list[requests.Response | Exception] = []
        self.always: requests.Response = _answer()
        self.calls = 0

    def __call__(self, *args: Any, **kwargs: Any) -> requests.Response:
        self.calls += 1
        step = self.script.pop(0) if self.script else self.always
        if isinstance(step, Exception):
            raise step
        return step


@pytest.fixture(autouse=True)
def resend(monkeypatch: pytest.MonkeyPatch, settings: Any) -> _Resend:
    settings.EMAIL_BACKEND = "anymail.backends.resend.EmailBackend"
    settings.ANYMAIL = {"RESEND_API_KEY": "re_made_up"}
    settings.EMAIL_MONTHLY_BUDGET = 10
    settings.EMAIL_BUDGET_WARNING_PERCENT = 80
    monkeypatch.setitem(send_queued_email.app.conf, "task_eager_propagates", False)
    monkeypatch.setattr(tasks, "retry_countdown", lambda retries: 0.0)
    fake = _Resend()
    monkeypatch.setattr(requests.Session, "request", fake)
    return fake


def _row() -> QueuedEmail:
    return QueuedEmail.objects.create(
        template=TEMPLATE,
        from_email="OPEN <noreply@example.org>",
        to=TO,
        subject=SUBJECT,
        body=BODY,
    )


def _events() -> list[dict[str, Any]]:
    sentry_sdk.flush()
    return items("event")


def _alerts() -> list[str]:
    return [
        event["tags"]["limit_alert"]
        for event in _events()
        if "limit_alert" in event.get("tags", {})
    ]


@pytest.mark.usefixtures("sentry_on")
def test_the_month_is_counted_as_the_emails_go_out() -> None:
    for _ in range(10):
        send_queued_email.delay(_row().pk)

    assert _alerts() == ["monthly-warning", "monthly-reached"]


@pytest.mark.usefixtures("sentry_on")
def test_the_providers_number_is_read_from_its_answer(resend: _Resend) -> None:
    resend.always = _answer(used="8")

    send_queued_email.delay(_row().pk)

    [event] = _events()
    assert event["contexts"]["mail_limit"]["source"] == "provider"
    assert event["contexts"]["mail_limit"]["used"] == 8


@pytest.mark.usefixtures("sentry_on")
@pytest.mark.parametrize("limit", ["daily", "monthly"])
def test_every_try_of_many_refused_emails_is_one_event(
    resend: _Resend, limit: str
) -> None:
    resend.always = _answer(429, f"{limit}_quota_exceeded")

    for _ in range(4):
        send_queued_email.delay(_row().pk)

    assert resend.calls == 4 * (tasks.MAX_RETRIES + 1)
    assert not QueuedEmail.objects.exists()
    # The line of each lost email is a warning, and so not an event too.
    [event] = _events()
    assert event["tags"] == {"limit_alert": f"refused-{limit}"}


@pytest.mark.parametrize(
    ("answer", "level"),
    [
        (_answer(429, "daily_quota_exceeded"), logging.WARNING),
        (_answer(429, "monthly_quota_exceeded"), logging.WARNING),
        (_answer(429, "rate_limit_exceeded"), logging.ERROR),
        (_answer(503), logging.ERROR),
        (_answer(422, "daily_quota_exceeded"), logging.ERROR),
    ],
)
def test_the_line_of_a_lost_email_is_an_error_unless_a_limit_refused_it(
    resend: _Resend,
    caplog: pytest.LogCaptureFixture,
    answer: requests.Response,
    level: int,
) -> None:
    resend.always = answer
    row = _row()

    send_queued_email.delay(row.pk)

    [line] = [r for r in caplog.records if "not sent" in r.message]
    assert line.levelno == level
    assert line.message == (
        f"Queued email {row.pk} ({TEMPLATE}) not sent: AnymailRequestsAPIError, "
        f"status {answer.status_code}. Deleted."
    )


@pytest.mark.usefixtures("sentry_on")
def test_a_short_rate_limit_sends_no_alert(resend: _Resend) -> None:
    resend.script = [_answer(429, "rate_limit_exceeded")]

    send_queued_email.delay(_row().pk)

    assert _events() == []


@pytest.mark.usefixtures("sentry_on")
def test_nothing_sent_to_sentry_holds_the_email(resend: _Resend) -> None:
    resend.script = [_answer(429, "daily_quota_exceeded", used="10")]

    send_queued_email.delay(_row().pk)

    events = _events()
    assert len(events) == 3
    text = json.dumps(events)
    for private in (TO, SUBJECT, BODY, TEMPLATE, "send_queued_email", "re_made_up"):
        assert private not in text
    for private in (TO, SUBJECT, BODY, "re_made_up"):
        assert private not in everything_sent()


# An alert never changes what happens to an email

# How a send went, how often Resend is asked, and whether the row stays.
BRANCHES: list[Any] = [
    pytest.param(_answer(used="10"), 1, False, id="sent"),
    pytest.param(_answer(429, "daily_quota_exceeded", "10"), 2, False, id="retried"),
    pytest.param(_answer(422, used="10"), 1, False, id="given up"),
    pytest.param(ValueError("made up"), 1, True, id="kept"),
    pytest.param(SoftTimeLimitExceeded(), 1, True, id="kept at the limit"),
]


def _run(row: QueuedEmail, stays: bool) -> None:
    result = send_queued_email.delay(row.pk)
    if stays:
        with pytest.raises(EmailSendFailed):
            result.get()
    else:
        assert result.get() is None


@pytest.mark.parametrize("wrong", [SoftTimeLimitExceeded, RuntimeError])
@pytest.mark.parametrize(("step", "calls", "stays"), BRANCHES)
def test_a_failure_of_sentry_never_repeats_or_loses_an_email(
    resend: _Resend, step: Any, calls: int, stays: bool, wrong: type[Exception]
) -> None:
    resend.script = [step]
    row = _row()

    with mock.patch.object(sentry_sdk, "capture_event", side_effect=wrong) as capture:
        _run(row, stays)

    assert capture.called is not stays
    assert resend.calls == calls
    assert QueuedEmail.objects.exists() is stays


def _retried_with(monkeypatch: pytest.MonkeyPatch, row: QueuedEmail) -> None:
    """Run the task once, and check that it asks for one retry as always."""
    monkeypatch.setattr(tasks, "retry_countdown", lambda retries: 42.0)
    retry = mock.Mock(return_value=Retry())
    monkeypatch.setattr(send_queued_email, "retry", retry)

    with pytest.raises(Retry):
        send_queued_email.run(row.pk)

    [call] = retry.call_args_list
    assert call.kwargs["countdown"] == 42.0
    assert isinstance(call.kwargs["exc"], EmailSendRetry)
    row.refresh_from_db()
    assert row.last_attempt_at is not None
    due = row.last_attempt_at + tasks.LEASE - timezone.now()
    assert timedelta(seconds=30) < due <= timedelta(seconds=42)


@pytest.mark.parametrize("wrong", [SoftTimeLimitExceeded, RuntimeError])
def test_a_failure_of_sentry_keeps_the_retry_and_its_countdown(
    resend: _Resend, monkeypatch: pytest.MonkeyPatch, wrong: type[Exception]
) -> None:
    resend.always = _answer(429, "daily_quota_exceeded")

    with mock.patch.object(sentry_sdk, "capture_event", side_effect=wrong) as capture:
        _retried_with(monkeypatch, _row())

    assert capture.called


@pytest.mark.usefixtures("sentry_on")
@pytest.mark.parametrize("fault", FAULTS)
def test_a_broken_valkey_keeps_the_retry_waits_once_and_sends_no_event(
    resend: _Resend, settings: Any, monkeypatch: pytest.MonkeyPatch, fault: Fault
) -> None:
    resend.always = _answer(429, "daily_quota_exceeded", used="10")

    with broken_valkey(fault, settings, monkeypatch) as gave_up:
        _retried_with(monkeypatch, _row())

    assert len(gave_up) == 1
    assert _events() == []


@pytest.mark.parametrize(("step", "calls", "stays"), BRANCHES)
def test_the_limits_come_after_the_outcome_and_the_counts(
    resend: _Resend,
    monkeypatch: pytest.MonkeyPatch,
    step: Any,
    calls: int,
    stays: bool,
) -> None:
    seen: list[tuple[str, int, bool]] = []

    def look(what: str) -> Any:
        def record(*args: Any, **kwargs: Any) -> None:
            rows = QueuedEmail.objects.all()
            # A released row is due again at once here, and a held one is not.
            held = rows.filter(last_attempt_at__gt=timezone.now() - tasks.LEASE)
            seen.append((what, rows.count(), held.exists()))

        return record

    resend.script = [step]
    row = _row()
    monkeypatch.setattr(delivery_counts, "count_email", look("count"))
    monkeypatch.setattr(provider_limits, "note_send", look("limits"))

    _run(row, stays)

    tries = [(1, False), (0, False)][2 - calls :] if not stays else [(1, True)]
    assert seen == [(what, *state) for state in tries for what in ("count", "limits")]


def test_an_email_that_could_not_be_built_has_no_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    note = mock.Mock()
    monkeypatch.setattr(provider_limits, "note_send", note)
    monkeypatch.setattr(tasks, "build_message", mock.Mock(side_effect=ValueError))

    _run(_row(), stays=True)

    [call] = note.call_args_list
    message, failure = call.args
    assert message is None
    assert isinstance(failure, ValueError)
