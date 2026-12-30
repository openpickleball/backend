"""The breached password check counts how each call went, and nothing about
the password (#820, ADR 0165, OD32). Made-up data only."""

from email.message import Message
from http.client import BadStatusLine, IncompleteRead, RemoteDisconnected
from typing import Any
from urllib.error import HTTPError, URLError

import pytest

from apps.accounts.breached import BreachServiceError, is_breached
from apps.accounts.tests.breach import FakeBreachService
from config import counters, service_calls
from config.service_calls import Result, Service
from config.tests.counter_store import CounterStore

PASSWORD = "made-up-Quillfeather-Passw0rd"

type Recorded = list[tuple[Any, ...]]


@pytest.fixture
def recorded(monkeypatch: pytest.MonkeyPatch) -> Recorded:
    calls: Recorded = []
    monkeypatch.setattr(service_calls, "record", lambda *args: calls.append(args))
    return calls


@pytest.mark.parametrize("listed", [False, True])
def test_od32_an_answer_is_a_success_whatever_it_says(
    breach_service: FakeBreachService, recorded: Recorded, listed: bool
) -> None:
    """No time is passed on either."""
    if listed:
        breach_service.add(PASSWORD)

    assert is_breached(PASSWORD) is listed

    assert recorded == [(Service.PASSWORDS, Result.SUCCESS)]


def _http_error(status: int) -> HTTPError:
    return HTTPError("https://example.org/ABCDE", status, "Made up", Message(), None)


@pytest.mark.parametrize(
    ("error", "result"),
    [
        (_http_error(403), Result.REFUSED),
        (_http_error(429), Result.RATE_LIMITED),
        (_http_error(503), Result.SERVER_ERROR),
        (_http_error(302), Result.SERVER_ERROR),
        (TimeoutError(), Result.TIMEOUT),
        (URLError(TimeoutError()), Result.TIMEOUT),
        (URLError(ConnectionRefusedError()), Result.NO_CONNECTION),
        (URLError("made up"), Result.NO_CONNECTION),
        (ConnectionResetError(), Result.NO_CONNECTION),
        (RemoteDisconnected("made up"), Result.NO_CONNECTION),
        (BreachServiceError(), Result.SERVER_ERROR),
        (BadStatusLine("made up"), Result.SERVER_ERROR),
        (IncompleteRead(b""), Result.SERVER_ERROR),
        (UnicodeDecodeError("ascii", b"\xff", 0, 1, "made up"), Result.SERVER_ERROR),
    ],
    ids=repr,
)
def test_a_failure_is_counted_and_the_password_is_accepted(
    breach_service: FakeBreachService,
    recorded: Recorded,
    error: Exception,
    result: Result,
) -> None:
    breach_service.error = error

    assert is_breached(PASSWORD) is False

    assert recorded == [(Service.PASSWORDS, result)]


def test_an_answer_that_is_no_list_is_a_server_error(
    breach_service: FakeBreachService, recorded: Recorded
) -> None:
    breach_service.body = "<html>made up</html>"

    assert is_breached(PASSWORD) is False

    assert recorded == [(Service.PASSWORDS, Result.SERVER_ERROR)]


def test_a_password_that_is_never_sent_is_not_counted(recorded: Recorded) -> None:
    assert is_breached("made-up-\ud800") is False

    assert recorded == []


@pytest.mark.parametrize("listed", [False, True])
@pytest.mark.parametrize("failing", [False, True])
def test_od18_broken_counters_change_no_answer(
    breach_service: FakeBreachService,
    monkeypatch: pytest.MonkeyPatch,
    listed: bool,
    failing: bool,
) -> None:
    def write(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError

    monkeypatch.setattr(counters, "write", write)
    if listed:
        breach_service.add(PASSWORD)
    if failing:
        breach_service.error = TimeoutError()

    assert is_breached(PASSWORD) is (listed and not failing)


def test_od3_the_counters_get_nothing_of_the_password(
    breach_service: FakeBreachService, counter_store: CounterStore
) -> None:
    is_breached(PASSWORD)

    [prefix] = breach_service.prefixes
    written = " ".join(counter_store.written)
    assert "passwords:last" in written
    assert prefix not in written
    assert PASSWORD not in written
