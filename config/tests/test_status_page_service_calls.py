"""The status page alert counts how each call to GitHub went (#820, ADR
0165). Made-up answers only."""

import logging
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from celery.exceptions import SoftTimeLimitExceeded
from django.core.cache import cache

from apps.outbound_http.client import (
    DestinationRefused,
    FailureReason,
    OutboundRequestFailed,
    OutboundResponse,
    RefusalReason,
    ResponseHeaders,
    ResponseTooLarge,
)
from config import counters, service_calls, status_page_alert
from config.service_calls import Result, Service
from config.status_page_alert import LAST_CHECK_CACHE_KEY, check_runs

NOW = datetime(2026, 12, 21, 15, 0, tzinfo=UTC)

type Recorded = list[tuple[Service, Result | None]]


def _answer(status: int, **headers: str) -> OutboundResponse:
    named = {name.replace("_", "-"): value for name, value in headers.items()}
    return OutboundResponse(status=status, headers=ResponseHeaders(named), body=b"{}")


def _use(monkeypatch: pytest.MonkeyPatch, answer: Any) -> None:
    def get(url: str) -> OutboundResponse:
        if isinstance(answer, Exception):
            raise answer
        assert isinstance(answer, OutboundResponse)
        return answer

    monkeypatch.setattr(status_page_alert, "_get", get)


@pytest.mark.parametrize(
    ("answer", "result"),
    [
        # What the answer says about the checks does not matter.
        (_answer(200), Result.SUCCESS),
        (_answer(403), Result.REFUSED),
        (_answer(403, x_ratelimit_remaining="12"), Result.REFUSED),
        (_answer(403, x_ratelimit_remaining="0"), Result.RATE_LIMITED),
        (_answer(403, retry_after="60"), Result.RATE_LIMITED),
        (_answer(429), Result.RATE_LIMITED),
        (_answer(500, retry_after="60"), Result.SERVER_ERROR),
        (_answer(301), Result.SERVER_ERROR),
        (OutboundRequestFailed(FailureReason.TIMEOUT), Result.TIMEOUT),
        (OutboundRequestFailed(FailureReason.TLS), Result.NO_CONNECTION),
        (DestinationRefused(RefusalReason.DNS), Result.NO_CONNECTION),
        (DestinationRefused(RefusalReason.ADDRESS), None),
        (ResponseTooLarge(), Result.SERVER_ERROR),
        (SoftTimeLimitExceeded(), Result.TIMEOUT),
    ],
    ids=repr,
)
def test_each_read_is_counted_once(
    monkeypatch: pytest.MonkeyPatch, answer: Any, result: Result | None
) -> None:
    calls: Recorded = []

    def record(service: Service, result: Result | None, took: float) -> None:
        assert took >= 0
        calls.append((service, result))

    monkeypatch.setattr(service_calls, "record_at_end", record)
    _use(monkeypatch, answer)

    check_runs(NOW)

    assert calls == [(Service.STATUS_CHECKS, result)]


@pytest.mark.parametrize("error", [SoftTimeLimitExceeded, RuntimeError])
@pytest.mark.parametrize(
    "answer", [_answer(200), OutboundRequestFailed(FailureReason.TIMEOUT)], ids=repr
)
def test_od18_broken_counters_never_hide_a_stopped_timer(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    error: type[Exception],
    answer: Any,
) -> None:
    def write(*args: Any, **kwargs: Any) -> None:
        raise error

    monkeypatch.setattr(service_calls, "is_on", lambda service: True)
    monkeypatch.setattr(counters, "write", write)
    cache.set(LAST_CHECK_CACHE_KEY, NOW - timedelta(minutes=61))
    _use(monkeypatch, answer)

    check_runs(NOW)

    assert [r.levelno for r in caplog.records if "look stopped" in r.getMessage()] == [
        logging.ERROR
    ]
