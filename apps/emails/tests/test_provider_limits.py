"""The month's email limit, and the emails that the provider refuses for a limit
(#955). Each alert goes out once. Made-up values only."""

import json
import multiprocessing
import re
import threading
from datetime import UTC, date, datetime
from typing import Any
from unittest import mock

import pytest
import requests
import sentry_sdk
from anymail.exceptions import AnymailAPIError, AnymailRequestsAPIError
from celery.exceptions import SoftTimeLimitExceeded
from django.core.mail import EmailMessage

from apps.emails import budget, limit_alerts, provider_limits
from config import counters
from config.tests.counter_store import CounterStore, wait_for_the_helper
from config.tests.sentry_client import items

DAY = date(2026, 12, 30)
MONTH_HASH = "open-counters:email-limits:2026-12"
DAY_HASH = "open-counters:email-limits:2026-12-30"
HEADER = "x-resend-monthly-quota"


@pytest.fixture(autouse=True)
def _limits(settings: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    settings.EMAIL_DAILY_BUDGET = 100
    settings.EMAIL_MONTHLY_BUDGET = 10
    settings.EMAIL_BUDGET_WARNING_PERCENT = 80
    monkeypatch.setattr(budget, "_today", lambda: DAY)


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The clock of the counters' pause."""
    now = [1000.0]
    monkeypatch.setattr(counters, "_clock", lambda: now[0])
    return now


def _response(
    status: int = 200, body: bytes | object = None, used: str | None = None
) -> requests.Response:
    response = requests.Response()
    response.status_code = status
    response._content = body if isinstance(body, bytes) else json.dumps(body).encode()
    if used is not None:
        response.headers[HEADER] = used
    return response


def _sent(used: str | None = None) -> EmailMessage:
    """A message that the provider accepted."""
    message = EmailMessage()
    message.anymail_status = mock.Mock(esp_response=_response(used=used))  # type: ignore[attr-defined]
    return message


def _error(
    status: int = 429, body: bytes | object = None, used: str | None = None
) -> AnymailRequestsAPIError:
    return AnymailRequestsAPIError("made up", response=_response(status, body, used))


def _refusal(limit: str = "daily", used: str | None = None) -> AnymailRequestsAPIError:
    return _error(
        body={"statusCode": 429, "name": f"{limit}_quota_exceeded"}, used=used
    )


def _accept(times: int = 1, used: str | None = None) -> None:
    for _ in range(times):
        provider_limits.note_send(_sent(used), None)


def _events() -> list[dict[str, Any]]:
    sentry_sdk.flush()
    return items("event")


def _kinds() -> list[str]:
    return [event["tags"]["limit_alert"] for event in _events()]


# What a refusal is


@pytest.mark.parametrize("limit", ["daily", "monthly"])
def test_a_quota_error_names_its_limit(limit: str) -> None:
    assert provider_limits.refused_limit(_refusal(limit)) == limit


@pytest.mark.parametrize(
    "failure",
    [
        None,
        ValueError("made up"),
        SoftTimeLimitExceeded(),
        AnymailAPIError("made up"),
        AnymailRequestsAPIError("made up"),
        _error(body={"name": "rate_limit_exceeded"}),
        _error(body={"name": ["daily_quota_exceeded"]}),
        _error(body={"name": {"daily_quota_exceeded": 1}}),
        _error(body={"name": None}),
        _error(body={}),
        _error(body=["daily_quota_exceeded"]),
        _error(body="daily_quota_exceeded"),
        _error(body=b""),
        _error(body=b"<p>daily_quota_exceeded</p>"),
        _error(body=b"\xff\xfe\x00daily_quota_exceeded"),
        _error(body=b"[" * 100_000),
        _error(status=403, body={"name": "daily_quota_exceeded"}),
        _error(status=500, body={"name": "monthly_quota_exceeded"}),
        requests.HTTPError("made up", response=_refusal().response),
    ],
)
def test_any_other_failure_is_no_refusal_for_a_limit(failure: Exception | None) -> None:
    assert provider_limits.refused_limit(failure) is None


@pytest.mark.parametrize("error", [SoftTimeLimitExceeded, RecursionError])
def test_nothing_that_goes_wrong_while_reading_the_error_reaches_the_task(
    error: type[Exception],
) -> None:
    """The task has not deleted the row yet."""
    with mock.patch.object(requests.Response, "json", side_effect=error):
        assert provider_limits.refused_limit(_refusal()) is None


# The provider's own number


@pytest.mark.parametrize(
    ("value", "used"),
    [("0", 0), ("2450", 2450), (" 7 ", 7), ("999999999", 999_999_999)],
)
def test_the_providers_number_is_read(value: str, used: int) -> None:
    assert provider_limits.monthly_used(_response(used=value)) == used


@pytest.mark.parametrize(
    "value",
    [None, "", " ", "-1", "+5", "1.5", "1,000", "5/3000", "1e3", "٣", "1234567890"],
)
def test_a_number_in_another_form_is_not_used(value: str | None) -> None:
    assert provider_limits.monthly_used(_response(used=value)) is None


# The month


@pytest.mark.usefixtures("sentry_on")
@pytest.mark.parametrize(
    ("sends", "kinds"),
    [
        (7, []),
        (8, ["monthly-warning"]),
        (9, ["monthly-warning"]),
        (10, ["monthly-warning", "monthly-reached"]),
        (14, ["monthly-warning", "monthly-reached"]),
    ],
)
def test_the_month_sends_one_event_at_each_limit(sends: int, kinds: list[str]) -> None:
    _accept(sends)

    assert _kinds() == kinds


@pytest.mark.usefixtures("sentry_on")
def test_the_events_say_what_is_used(caplog: pytest.LogCaptureFixture) -> None:
    _accept(10)

    warning, reached = _events()
    assert warning["message"] == "Email: 8 of 10 monthly sends used in 2026-12 (UTC)."
    assert warning["contexts"]["mail_limit"] == {
        "used": 8,
        "limit": 10,
        "source": "open",
        "period": "2026-12",
    }
    assert warning["fingerprint"] == ["email-limit", "monthly-warning", "2026-12", "10"]
    assert reached["message"] == (
        "Email: the monthly limit is reached, with 10 of 10 sends used in 2026-12 "
        "(UTC). OPEN still tries to send every email, but the provider may refuse it."
    )
    assert [
        r.message for r in caplog.records if r.name == provider_limits.__name__
    ] == [
        "Email limit: 8 of 10 monthly sends used (open).",
        "Email limit reached: 10 of 10 monthly sends used (open).",
    ]


@pytest.mark.usefixtures("sentry_on")
def test_a_new_month_sends_again(monkeypatch: pytest.MonkeyPatch) -> None:
    _accept(8)
    monkeypatch.setattr(budget, "_today", lambda: date(2027, 1, 1))
    _accept(8)

    assert [event["contexts"]["mail_limit"]["period"] for event in _events()] == [
        "2026-12",
        "2027-01",
    ]


@pytest.mark.usefixtures("sentry_on")
def test_the_providers_number_wins_over_a_lower_count() -> None:
    _accept(used="8")

    [event] = _events()
    assert event["contexts"]["mail_limit"]["used"] == 8
    assert event["contexts"]["mail_limit"]["source"] == "provider"


@pytest.mark.usefixtures("sentry_on")
def test_the_providers_number_wins_over_a_higher_count() -> None:
    _accept(12, used="3")

    assert _kinds() == []


@pytest.mark.usefixtures("sentry_on")
def test_a_number_in_another_form_falls_back_to_the_count() -> None:
    _accept(8, used="2450/3000")

    [event] = _events()
    assert event["contexts"]["mail_limit"]["source"] == "open"


@pytest.mark.usefixtures("sentry_on")
def test_a_backend_without_an_answer_is_counted() -> None:
    for _ in range(8):
        provider_limits.note_send(EmailMessage(), None)

    assert _kinds() == ["monthly-warning"]


def test_only_an_accepted_email_is_counted(counter_store: CounterStore) -> None:
    provider_limits.note_send(EmailMessage(), _error(status=500))
    provider_limits.note_send(None, ValueError("made up"))
    assert counter_store.hashes == {}

    _accept()

    assert counter_store.hashes == {MONTH_HASH: {"sent": "1"}}


@pytest.mark.usefixtures("sentry_on")
def test_an_error_with_the_providers_number_is_judged() -> None:
    provider_limits.note_send(EmailMessage(), _error(status=500, used="10"))

    assert _kinds() == ["monthly-warning", "monthly-reached"]


# Refusals


@pytest.mark.usefixtures("sentry_on")
def test_a_day_with_refusals_sends_one_event(caplog: pytest.LogCaptureFixture) -> None:
    for limit in ("daily", "daily", "monthly"):
        provider_limits.note_send(EmailMessage(), _refusal(limit))

    [event] = _events()
    assert event["tags"] == {"limit_alert": "refused-daily"}
    assert event["contexts"]["mail_limit"] == {"limit": 100, "period": "2026-12-30"}
    assert event["message"] == (
        "Email: the provider refused an email on 2026-12-30 (UTC), because its daily "
        "limit is used up. OPEN's setting for that limit is 100. OPEN tries each "
        "refused email for about 15 minutes and then drops it."
    )
    assert [
        r.message for r in caplog.records if r.name == provider_limits.__name__
    ] == [
        "Email limit: the provider refused an email for its daily limit (setting: 100)."
    ]


@pytest.mark.usefixtures("sentry_on")
def test_a_monthly_refusal_and_its_month_are_both_told() -> None:
    provider_limits.note_send(EmailMessage(), _refusal("monthly", used="10"))

    *_, refused = events = _events()
    assert [event["tags"]["limit_alert"] for event in events] == [
        "monthly-warning",
        "monthly-reached",
        "refused-monthly",
    ]
    assert refused["contexts"]["mail_limit"]["limit"] == 10


@pytest.mark.usefixtures("sentry_on")
def test_refusals_of_a_new_day_send_again(monkeypatch: pytest.MonkeyPatch) -> None:
    provider_limits.note_send(EmailMessage(), _refusal())
    monkeypatch.setattr(budget, "_today", lambda: date(2026, 12, 31))
    provider_limits.note_send(EmailMessage(), _refusal())

    assert _kinds() == ["refused-daily", "refused-daily"]


# What Valkey holds


def test_od32_a_key_ends_at_a_time_that_its_period_decides(
    counter_store: CounterStore,
) -> None:
    _accept(8)
    provider_limits.note_send(EmailMessage(), _refusal())

    assert counter_store.expires == {
        MONTH_HASH: int(datetime(2027, 1, 15, tzinfo=UTC).timestamp()),
        DAY_HASH: int(datetime(2027, 1, 2, tzinfo=UTC).timestamp()),
    }


def test_only_counts_and_claims_are_stored(counter_store: CounterStore) -> None:
    _accept(10)
    provider_limits.note_send(EmailMessage(), _refusal())

    holder = provider_limits._holder.name
    assert re.fullmatch(r"[0-9a-f]{16}", holder)
    assert counter_store.hashes == {
        MONTH_HASH: {"sent": "10", "warned:10": holder, "reached:10": holder},
        DAY_HASH: {"refused": holder},
    }


# Once, whatever happens


@pytest.mark.usefixtures("sentry_on")
def test_many_threads_send_one_event_each() -> None:
    start = threading.Barrier(8)

    def work() -> None:
        start.wait()
        for _ in range(10):
            provider_limits.note_send(EmailMessage(), _refusal("monthly", used="10"))

    threads = [threading.Thread(target=work) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert sorted(_kinds()) == ["monthly-reached", "monthly-warning", "refused-monthly"]


@pytest.mark.usefixtures("sentry_on")
def test_another_process_never_tells_what_one_has_claimed(
    counter_store: CounterStore, clock: list[float]
) -> None:
    """Even when the one that holds the claim has not told anybody yet."""
    counter_store.lost_replies = 1
    refused = _refusal("monthly", used="10")
    provider_limits.note_send(EmailMessage(), _refusal())
    wait_for_the_helper()
    clock[0] += 60
    first = provider_limits._holder
    provider_limits.forget()

    for _ in range(3):
        provider_limits.note_send(EmailMessage(), refused)

    # The second process holds only what the first had not claimed.
    assert _kinds() == ["monthly-warning", "monthly-reached"]

    provider_limits._holder = first
    for _ in range(3):
        provider_limits.note_send(EmailMessage(), refused)

    assert _kinds() == ["monthly-warning", "monthly-reached", "refused-monthly"]


def test_a_forked_child_has_a_name_of_its_own() -> None:
    context = multiprocessing.get_context("fork")
    here, there = context.Pipe()

    child = context.Process(target=lambda: there.send(provider_limits._holder.name))
    child.start()
    try:
        assert here.poll(30)
        assert here.recv() != provider_limits._holder.name
    finally:
        child.kill()
        child.join()


@pytest.mark.usefixtures("sentry_on")
def test_a_time_limit_during_one_alert_leaves_the_next_for_later() -> None:
    failure = _error(status=500, used="10")
    with mock.patch.object(
        sentry_sdk, "capture_event", side_effect=SoftTimeLimitExceeded
    ) as capture:
        provider_limits.note_send(EmailMessage(), failure)
    assert capture.call_count == 1

    provider_limits.note_send(EmailMessage(), failure)

    assert _kinds() == ["monthly-reached"]


def test_what_was_told_takes_little_memory() -> None:
    holder = provider_limits._Holder()

    for number in range(500):
        assert holder.first_time("made-up", str(number))

    assert len(holder._told) == provider_limits.TOLD_KEPT
    assert not holder.first_time("made-up", "499")


@pytest.mark.usefixtures("sentry_on")
def test_without_valkey_nothing_is_sent_and_later_one_event_is(
    counter_store: CounterStore, clock: list[float]
) -> None:
    counter_store.error = ConnectionError("made up")
    for _ in range(50):
        provider_limits.note_send(EmailMessage(), _refusal())
        wait_for_the_helper()
        clock[0] += 60
    assert _kinds() == []

    counter_store.error = None
    for _ in range(3):
        provider_limits.note_send(EmailMessage(), _refusal())

    assert _kinds() == ["refused-daily"]


@pytest.mark.usefixtures("sentry_on")
def test_a_failure_of_sentry_does_not_send_the_alert_twice() -> None:
    with mock.patch.object(sentry_sdk, "capture_event", side_effect=RuntimeError):
        provider_limits.note_send(EmailMessage(), _refusal())
    provider_limits.note_send(EmailMessage(), _refusal())

    assert _kinds() == []


@pytest.mark.parametrize("error", [SoftTimeLimitExceeded, RuntimeError])
@pytest.mark.parametrize("place", ["write", "send"])
@pytest.mark.parametrize("failure", [None, _refusal(used="10")])
def test_nothing_reaches_the_task(
    monkeypatch: pytest.MonkeyPatch,
    error: type[Exception],
    place: str,
    failure: Exception | None,
) -> None:
    broken = mock.Mock(side_effect=error)
    monkeypatch.setattr(counters if place == "write" else limit_alerts, place, broken)

    provider_limits.note_send(_sent(used="10"), failure)

    assert broken.called


def test_an_error_of_its_own_is_logged_by_class(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(counters, "write", mock.Mock(side_effect=RuntimeError("zq")))

    _accept()

    assert caplog.messages == ["The email limits were not checked (RuntimeError)."]
