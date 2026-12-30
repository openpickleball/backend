"""The send task counts how each call to Resend went (#820, ADR 0165).

The real anymail backend runs, and only its HTTP session is replaced, so each
error is the one the library raises. Made-up addresses and keys only.
"""

import json
from typing import Any

import pytest
import requests
from celery.exceptions import SoftTimeLimitExceeded
from django.utils import timezone

from apps.emails import tasks
from apps.emails.models import QueuedEmail
from apps.emails.services import build_message
from apps.emails.tasks import EmailSendFailed, send_queued_email
from config import counters, service_calls
from config.service_calls import Result, Service
from config.tests.counter_store import CounterStore

pytestmark = pytest.mark.django_db

NOW = 1_767_000_123.0
TO = "robin.quillfeather@example.org"


def _answer(status: int, body: object = None) -> requests.Response:
    response = requests.Response()
    response.status_code = status
    response.reason = "Made up"
    response._content = json.dumps(body or {"id": "made-up"}).encode()
    return response


class _Resend:
    """Answers each request with the next step of ``script``."""

    def __init__(self) -> None:
        self.script: list[requests.Response | Exception] = []
        self.calls = 0

    def __call__(self, *args: Any, **kwargs: Any) -> requests.Response:
        self.calls += 1
        step = self.script.pop(0) if self.script else _answer(200)
        if isinstance(step, Exception):
            raise step
        return step


@pytest.fixture(autouse=True)
def resend(monkeypatch: pytest.MonkeyPatch, settings: Any) -> _Resend:
    settings.EMAIL_BACKEND = "anymail.backends.resend.EmailBackend"
    settings.ANYMAIL = {"RESEND_API_KEY": "re_made_up"}
    monkeypatch.setitem(send_queued_email.app.conf, "task_eager_propagates", False)
    monkeypatch.setattr(tasks, "retry_countdown", lambda retries: 0.0)
    monkeypatch.setattr(service_calls, "_time", lambda: NOW)
    fake = _Resend()
    monkeypatch.setattr(requests.Session, "request", fake)
    return fake


@pytest.fixture
def row() -> QueuedEmail:
    return QueuedEmail.objects.create(
        template="account/email/password_reset_key",
        from_email="OPEN <noreply@example.org>",
        to=TO,
        subject="Made up",
        body="Made up",
        html="<p>Made up</p>",
    )


def _counted() -> dict[str, int]:
    """The results counted, without the time ranges."""
    [counts], _ = service_calls.read_counts([NOW])
    return {
        name.removeprefix("email:"): count
        for name, count in counts.items()
        if name.removeprefix("email:") in set(Result)
    }


@pytest.mark.parametrize(
    ("step", "result"),
    [
        (_answer(422), Result.REFUSED),
        (_answer(403), Result.REFUSED),
        (_answer(200, ["not", "an", "answer"]), Result.SERVER_ERROR),
        (_answer(301), Result.SERVER_ERROR),
    ],
    ids=["422", "403", "unreadable", "301"],
)
def test_an_answer_that_ends_the_email_is_counted_once(
    resend: _Resend, row: QueuedEmail, step: Any, result: Result
) -> None:
    resend.script = [step]

    send_queued_email.delay(row.pk)

    assert _counted() == {result: 1}
    assert not QueuedEmail.objects.exists()


@pytest.mark.parametrize(
    ("step", "result"),
    [
        (_answer(429), Result.RATE_LIMITED),
        (_answer(500), Result.SERVER_ERROR),
        (requests.ReadTimeout("made up"), Result.TIMEOUT),
        (requests.ConnectTimeout("made up"), Result.TIMEOUT),
        (requests.ConnectionError("made up"), Result.NO_CONNECTION),
        (requests.exceptions.SSLError("made up"), Result.NO_CONNECTION),
    ],
    ids=["429", "500", "read timeout", "connect timeout", "refused", "TLS"],
)
def test_a_failure_and_its_retry_are_both_counted(
    resend: _Resend, row: QueuedEmail, step: Any, result: Result
) -> None:
    resend.script = [step]

    send_queued_email.delay(row.pk)

    assert resend.calls == 2
    assert _counted() == {result: 1, Result.SUCCESS: 1}
    assert not QueuedEmail.objects.exists()


def test_a_send_that_the_task_limit_ends_is_a_timeout(
    resend: _Resend, row: QueuedEmail
) -> None:
    resend.script = [SoftTimeLimitExceeded()]

    with pytest.raises(EmailSendFailed):
        send_queued_email.delay(row.pk).get()

    assert _counted() == {Result.TIMEOUT: 1}
    assert QueuedEmail.objects.exists()


@pytest.mark.parametrize("missing", ["key", "address"])
def test_opens_own_mistake_is_not_counted(
    resend: _Resend, row: QueuedEmail, settings: Any, missing: str
) -> None:
    if missing == "key":
        settings.ANYMAIL = {}
    else:
        QueuedEmail.objects.update(to="not an address")

    send_queued_email.delay(row.pk)

    assert resend.calls == 0
    assert _counted() == {}


def test_another_backend_is_not_counted(row: QueuedEmail, settings: Any) -> None:
    settings.EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"

    send_queued_email.delay(row.pk)

    assert _counted() == {}


# Counting never changes what happens to an email

# How a send went, how often Resend is asked, and whether the row stays.
BRANCHES: list[Any] = [
    pytest.param(_answer(200), 1, False, id="sent"),
    pytest.param(_answer(500), 2, False, id="retried"),
    pytest.param(_answer(422), 1, False, id="given up"),
    pytest.param(ValueError("made up"), 1, True, id="kept"),
    pytest.param(SoftTimeLimitExceeded(), 1, True, id="kept at the limit"),
]


@pytest.fixture(params=["limit", "error", "valkey"])
def broken_counters(
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
    counter_store: CounterStore,
) -> None:
    """Each way in which counting can go wrong."""

    def write(*args: Any, **kwargs: Any) -> None:
        raise SoftTimeLimitExceeded if request.param == "limit" else RuntimeError

    if request.param == "valkey":
        counter_store.error = ConnectionError("made up")
    else:
        monkeypatch.setattr(counters, "write", write)


@pytest.mark.usefixtures("broken_counters")
@pytest.mark.parametrize(("step", "calls", "stays"), BRANCHES)
def test_od18_counting_never_sends_twice_or_loses_an_email(
    resend: _Resend, row: QueuedEmail, step: Any, calls: int, stays: bool
) -> None:
    resend.script = [step]

    result = send_queued_email.delay(row.pk)

    assert resend.calls == calls
    assert QueuedEmail.objects.exists() is stays
    if stays:
        with pytest.raises(EmailSendFailed):
            result.get()
    else:
        assert result.get() is None


@pytest.mark.parametrize(("step", "calls", "stays"), BRANCHES)
def test_a_call_is_counted_after_its_outcome_is_stored(
    resend: _Resend,
    row: QueuedEmail,
    monkeypatch: pytest.MonkeyPatch,
    step: Any,
    calls: int,
    stays: bool,
) -> None:
    """So a worker that dies while counting has lost no more than a count."""
    resend.script = [step]
    seen: list[tuple[int, bool]] = []

    def record(service: Service, result: Result | None, took: float) -> None:
        rows = QueuedEmail.objects.all()
        # A released row is due again at once here, and a held one is not.
        held = rows.filter(last_attempt_at__gt=timezone.now() - tasks.LEASE)
        seen.append((rows.count(), held.exists()))

    monkeypatch.setattr(service_calls, "record_at_end", record)

    send_queued_email.delay(row.pk)

    if stays:
        assert seen == [(1, True)]
    elif calls == 2:
        assert seen == [(1, False), (0, False)]
    else:
        assert seen == [(0, False)]


def test_only_the_call_to_the_provider_is_timed(
    row: QueuedEmail, resend: _Resend, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = [0.0]
    recorded: list[Any] = []

    def build(row: QueuedEmail) -> Any:
        now[0] += 100
        return build_message(row)

    def post(*args: Any, **kwargs: Any) -> requests.Response:
        now[0] += 2
        return _answer(200)

    monkeypatch.setattr(service_calls, "clock", lambda: now[0])
    monkeypatch.setattr(tasks, "build_message", build)
    monkeypatch.setattr(requests.Session, "request", post)
    monkeypatch.setattr(service_calls, "record", lambda *args: recorded.append(args))

    send_queued_email.delay(row.pk)

    assert recorded == [(Service.EMAIL, Result.SUCCESS, 2.0)]


def test_a_time_limit_before_the_call_is_not_the_providers(
    row: QueuedEmail, resend: _Resend, monkeypatch: pytest.MonkeyPatch
) -> None:
    def build(row: QueuedEmail) -> Any:
        raise SoftTimeLimitExceeded

    monkeypatch.setattr(tasks, "build_message", build)

    send_queued_email.delay(row.pk)

    assert resend.calls == 0
    assert _counted() == {}
