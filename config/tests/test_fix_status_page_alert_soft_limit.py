"""A read stopped by Celery's soft time limit is a failed read (#544).

The outbound client's total timeout does not cover the name lookup, so a
slow resolver can outlast the task's soft limit. Celery then raises
SoftTimeLimitExceeded, which is no OutboundHTTPError. The task failed
before it compared any time, so a stopped timer raised no alert.
"""

import logging
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
from celery.exceptions import SoftTimeLimitExceeded
from django.core.cache import cache

from apps.outbound_http.client import OutboundResponse
from config import status_page_alert
from config.status_page_alert import LAST_CHECK_CACHE_KEY, check_runs

NOW = datetime(2026, 12, 21, 15, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def slow_lookup(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    def get(url: str) -> OutboundResponse:
        raise SoftTimeLimitExceeded

    monkeypatch.setattr(status_page_alert, "_get", get)
    cache.clear()
    yield
    cache.clear()


@pytest.mark.parametrize(
    ("age", "levels"),
    [
        (timedelta(minutes=5), [logging.WARNING]),
        (timedelta(minutes=61), [logging.WARNING, logging.ERROR]),
    ],
)
def test_the_lateness_test_still_runs(
    caplog: pytest.LogCaptureFixture, age: timedelta, levels: list[int]
) -> None:
    cache.set(LAST_CHECK_CACHE_KEY, NOW - age)

    check_runs(NOW)

    records = [r for r in caplog.records if r.name == "config.status_page_alert"]
    assert [r.levelno for r in records] == levels
    assert "time" in records[0].getMessage()
