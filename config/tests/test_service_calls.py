"""What OPEN records about the calls it makes to outside services (#820,
ADR 0165, OD2, OD3, OD18, OD32). Made-up data only."""

from typing import Any

import pytest
from celery.exceptions import SoftTimeLimitExceeded

from apps.outbound_http.client import (
    DestinationRefused,
    FailureReason,
    OutboundHTTPError,
    OutboundRequestFailed,
    RefusalReason,
    ResponseTooLarge,
)
from config import counters, response_times, service_calls
from config.service_calls import Result, Service, State
from config.tests.counter_store import CounterStore

NOW = 1_767_000_123.7
WINDOW = "open-counters:services:1767000000"
STATE = "open-counters:service-state"
PASSWORDS_STATE = "open-counters:password-check-state"
DAY_START = 1_766_966_400
SECRET = "robin.quillfeather"
ANSWERED = (Result.SUCCESS, Result.REFUSED, Result.RATE_LIMITED, Result.SERVER_ERROR)
OPEN_SERVICES = [service for service in Service if service is not Service.PASSWORDS]


@pytest.fixture(autouse=True)
def _all_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(service_calls, "_time", lambda: NOW)
    monkeypatch.setattr(service_calls, "is_on", lambda service: True)


# What is written


@pytest.mark.parametrize("service", OPEN_SERVICES)
@pytest.mark.parametrize("result", Result)
def test_od3_a_call_writes_exactly_these_fields(
    counter_store: CounterStore, service: Service, result: Result
) -> None:
    service_calls.record(service, result, 0.3)

    failed = result is not Result.SUCCESS
    assert counter_store.written == [
        f"{WINDOW} {service}:{result} 1",
        *([f"{WINDOW} {service}:to_400ms 1"] if result in ANSWERED else []),
        f"{WINDOW} 21600",
        f"{STATE} {service}:last 1767000123",
        f"{STATE} {service}:result {result}",
        *(
            [f"{STATE} {service}:failures 1"]
            if failed
            else [
                f"{STATE} {service}:failures 0",
                f"{STATE} {service}:success 1767000123",
            ]
        ),
        f"{STATE} 2592000",
    ]
    assert counter_store.calls == 1


@pytest.mark.parametrize("result", Result)
def test_od32_a_password_check_writes_only_the_day_and_the_failures(
    counter_store: CounterStore, result: Result
) -> None:
    """The exact time is when somebody set a password."""
    service_calls.record(Service.PASSWORDS, result)

    failures = 0 if result is Result.SUCCESS else 1
    assert counter_store.written == [
        f"{PASSWORDS_STATE} passwords:last {DAY_START}",
        f"{PASSWORDS_STATE} passwords:failures {failures}",
        f"{PASSWORDS_STATE} {DAY_START + 30 * 24 * 60 * 60}",
    ]


def test_od32_the_time_a_password_check_took_is_dropped(
    counter_store: CounterStore,
) -> None:
    service_calls.record(Service.PASSWORDS, Result.SUCCESS, 0.3)

    assert not any("ms" in text for text in counter_store.written)
    assert WINDOW not in counter_store.hashes


def test_no_result_records_nothing(counter_store: CounterStore) -> None:
    service_calls.record(Service.EMAIL, None, 0.3)

    assert counter_store.calls == 0


def test_a_service_that_is_off_records_nothing(
    counter_store: CounterStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(service_calls, "is_on", lambda service: False)

    service_calls.record(Service.EMAIL, Result.SUCCESS, 0.3)

    assert counter_store.calls == 0


def test_od2_no_two_fields_of_a_window_have_one_name() -> None:
    assert not set(Result) & set(response_times.LABELS)


# It never breaks the call


@pytest.mark.parametrize("broken", ["write", "is_on"])
def test_od18_an_error_is_logged_by_its_class_only(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, broken: str
) -> None:
    def fail(*args: Any, **kwargs: Any) -> Any:
        raise ValueError(SECRET)

    monkeypatch.setattr(
        *((counters if broken == "write" else service_calls), broken, fail)
    )

    service_calls.record(Service.EMAIL, Result.SUCCESS, 0.3)

    assert "ValueError" in caplog.text
    assert SECRET not in caplog.text


def test_od18_a_valkey_that_does_not_answer_changes_nothing(
    counter_store: CounterStore,
) -> None:
    counter_store.error = ConnectionError(SECRET)

    service_calls.record(Service.EMAIL, Result.SUCCESS, 0.3)


def _limit(*args: Any, **kwargs: Any) -> Any:
    raise SoftTimeLimitExceeded


def test_a_tasks_time_limit_passes_through(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(counters, "write", _limit)

    with pytest.raises(SoftTimeLimitExceeded):
        service_calls.record(Service.PICTURES, Result.SUCCESS, 0.3)


def test_a_time_limit_is_dropped_when_only_short_work_is_left(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(counters, "write", _limit)

    service_calls.record_at_end(Service.EMAIL, Result.SUCCESS, 0.3)


def test_the_helper_thread_does_the_write(monkeypatch: pytest.MonkeyPatch) -> None:
    """A web process and a task both wait for it (OD18)."""
    options: list[dict[str, Any]] = []
    monkeypatch.setattr(
        counters, "write", lambda commands, **kwargs: options.append(kwargs)
    )

    service_calls.record(Service.EMAIL, Result.SUCCESS, 0.3)

    assert options == [{}]


# What is read


def test_the_state_remembers_the_failures_since_the_last_success(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = [NOW]
    monkeypatch.setattr(service_calls, "_time", lambda: now[0])
    service_calls.record(Service.EMAIL, Result.SUCCESS, 0.3)
    for result in (Result.TIMEOUT, Result.REFUSED):
        now[0] += 60
        service_calls.record(Service.EMAIL, result, 0.3)

    state = service_calls.read_state()

    assert state[Service.EMAIL] == State(
        last=int(NOW) + 120, success=int(NOW), failures=2, result=Result.REFUSED
    )
    assert set(state) == set(Service)
    assert state[Service.PUSH] == State()

    service_calls.record(Service.EMAIL, Result.SUCCESS, 0.3)

    assert service_calls.read_state()[Service.EMAIL].failures == 0


def test_the_password_check_is_read_with_the_others(
    counter_store: CounterStore,
) -> None:
    service_calls.record(Service.PASSWORDS, Result.TIMEOUT)
    counter_store.calls = 0

    state = service_calls.read_state()

    assert state[Service.PASSWORDS] == State(last=DAY_START, failures=1)
    assert counter_store.calls == 1


def test_a_field_that_is_not_known_is_ignored(counter_store: CounterStore) -> None:
    counter_store.hashes[STATE] = {
        "gone:last": "5",
        "email:last": "text",
        "email:result": "made_up",
        "email:other": "1",
        "email": "1",
        "push:failures": "2",
    }

    state = service_calls.read_state()

    assert state[Service.EMAIL] == State()
    assert state[Service.PUSH] == State(failures=2)


def test_the_counts_of_each_window_are_read() -> None:
    service_calls.record(Service.PUSH, Result.TIMEOUT, 9.0)

    assert service_calls.read_counts([NOW, NOW + 300]) == (
        [{"push:timeout": 1}, {}],
        True,
    )


def test_od23_the_worker_tells_that_no_call_is_not_a_gap(
    counter_store: CounterStore,
) -> None:
    assert service_calls.read_counts([NOW]) == ([{}], False)

    counter_store.hashes["open-counters:worker:1767000000"] = {"ticks": "1"}

    assert service_calls.read_counts([NOW]) == ([{}], True)


# Results


@pytest.mark.parametrize(
    ("status", "result"),
    [
        (200, Result.SUCCESS),
        (204, Result.SUCCESS),
        (301, Result.SERVER_ERROR),
        (400, Result.REFUSED),
        (403, Result.REFUSED),
        (404, Result.REFUSED),
        (429, Result.RATE_LIMITED),
        (500, Result.SERVER_ERROR),
        (503, Result.SERVER_ERROR),
        (100, Result.SERVER_ERROR),
    ],
)
def test_the_result_of_a_status(status: int, result: Result) -> None:
    assert service_calls.result_of_status(status) is result


def test_an_answer_that_could_not_be_used_is_no_success() -> None:
    assert service_calls.result_of_status(200, failed=True) is Result.SERVER_ERROR
    assert service_calls.result_of_status(429, failed=True) is Result.RATE_LIMITED


@pytest.mark.parametrize(
    ("error", "result"),
    [
        (OutboundRequestFailed(FailureReason.TIMEOUT), Result.TIMEOUT),
        (OutboundRequestFailed(FailureReason.TLS), Result.NO_CONNECTION),
        (OutboundRequestFailed(FailureReason.CONNECTION), Result.NO_CONNECTION),
        (OutboundRequestFailed(FailureReason.PROTOCOL), Result.SERVER_ERROR),
        (DestinationRefused(RefusalReason.DNS), Result.NO_CONNECTION),
        (DestinationRefused(RefusalReason.ADDRESS), None),
        (DestinationRefused(RefusalReason.HOST), None),
        (ResponseTooLarge(), Result.SERVER_ERROR),
        (OutboundHTTPError(), None),
        (ValueError(), None),
    ],
    ids=repr,
)
def test_the_result_of_an_error_of_the_outbound_client(
    error: Exception, result: Result | None
) -> None:
    assert service_calls.result_of_outbound_error(error) is result
