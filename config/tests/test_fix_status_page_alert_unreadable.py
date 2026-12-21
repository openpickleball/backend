"""A failed read never counts as a finished check (#544).

A failed read with nothing remembered stored the time of the read as if a
check had finished then. It outranked the real time a later read showed,
so the alert came up to an hour late, named the wrong time, and opened a
second issue. Only times of real checks may do that. The start of a spell
in which GitHub could not be read counts only while no real check is
known, and only for that spell.
"""

import json
import logging
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
import sentry_sdk
from django.core.cache import cache

from apps.outbound_http.client import (
    FailureReason,
    OutboundRequestFailed,
    OutboundResponse,
    ResponseHeaders,
)
from config import status_page_alert
from config.status_page_alert import LAST_CHECK_CACHE_KEY, check_runs

LOGGER = "config.status_page_alert"
MINUTE = timedelta(minutes=1)
LAST = datetime(2026, 12, 21, 11, 0, tzinfo=UTC)
FAILS = None


def at(hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 12, 21, hour, minute, tzinfo=UTC)


class Alerts(logging.Handler):
    """Each error's text, with the fingerprint Sentry would give it."""

    def __init__(self) -> None:
        super().__init__(level=logging.ERROR)
        self.texts: list[str] = []
        self.fingerprints: list[list[str] | None] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.texts.append(record.getMessage())
        self.fingerprints.append(sentry_sdk.get_current_scope()._fingerprint)


@pytest.fixture
def alerts() -> Iterator[Alerts]:
    cache.clear()
    handler = Alerts()
    log = logging.getLogger(LOGGER)
    log.addHandler(handler)
    yield handler
    log.removeHandler(handler)
    cache.clear()


def run(
    monkeypatch: pytest.MonkeyPatch, now: datetime, finished: datetime | None
) -> None:
    """One run of the check, whose read shows ``finished`` or fails."""

    def get(url: str) -> OutboundResponse:
        if finished is None:
            raise OutboundRequestFailed(FailureReason.TIMEOUT)
        ended = finished.strftime("%Y-%m-%dT%H:%M:%SZ")
        found = {"status": "completed", "conclusion": "success", "updated_at": ended}
        body = json.dumps({"workflow_runs": [found]}).encode()
        return OutboundResponse(200, ResponseHeaders({}), body)

    monkeypatch.setattr(status_page_alert, "_get", get)
    check_runs(now)


def test_a_failed_first_read_does_not_delay_or_rename_the_alert(
    alerts: Alerts, monkeypatch: pytest.MonkeyPatch
) -> None:
    run(monkeypatch, at(12, 7), FAILS)
    run(monkeypatch, at(12, 22), LAST)

    assert len(alerts.texts) == 1
    assert "no finished check since 2026-12-21 11:00 UTC" in alerts.texts[0]
    assert alerts.fingerprints == [["status-page-checks-late", LAST.isoformat()]]


def test_a_lost_cache_during_an_incident_opens_no_second_issue(
    alerts: Alerts, monkeypatch: pytest.MonkeyPatch
) -> None:
    run(monkeypatch, at(12, 7), LAST)
    cache.clear()
    run(monkeypatch, at(12, 22), FAILS)
    for minute in (37, 52):
        run(monkeypatch, at(12, minute), LAST)

    assert alerts.fingerprints == [["status-page-checks-late", LAST.isoformat()]] * 3


def test_an_alert_with_no_check_known_does_not_claim_one_finished(
    alerts: Alerts, monkeypatch: pytest.MonkeyPatch
) -> None:
    for minutes in (0, 60, 75, 90):
        run(monkeypatch, at(12) + minutes * MINUTE, FAILS)

    assert len(alerts.texts) == 2
    for text in alerts.texts:
        assert "no finished check since" not in text
        assert "OPEN has not been able to read" in text
        assert "since 2026-12-21 12:00 UTC" in text
    # One incident, one issue, and not the issue of a check at 12:00.
    assert alerts.fingerprints[0] == alerts.fingerprints[1]
    assert alerts.fingerprints[0] is not None
    assert alerts.fingerprints[0] != ["status-page-checks-late", at(12).isoformat()]


def test_a_later_spell_counts_from_its_own_first_failed_read(
    alerts: Alerts, monkeypatch: pytest.MonkeyPatch
) -> None:
    run(monkeypatch, at(12), FAILS)
    run(monkeypatch, at(12, 15), at(12, 10))
    # The remembered check is lost, and nothing else.
    cache.delete(LAST_CHECK_CACHE_KEY)

    run(monkeypatch, at(14), FAILS)
    run(monkeypatch, at(15), FAILS)
    assert alerts.texts == []

    run(monkeypatch, at(15, 15), FAILS)
    assert len(alerts.texts) == 1
    assert "since 2026-12-21 14:00 UTC" in alerts.texts[0]


def test_a_time_far_in_the_future_is_not_a_check(
    alerts: Alerts, monkeypatch: pytest.MonkeyPatch
) -> None:
    run(monkeypatch, at(12, 7), LAST + timedelta(days=365))
    run(monkeypatch, at(12, 22), LAST)

    assert alerts.fingerprints == [["status-page-checks-late", LAST.isoformat()]]


def test_a_time_a_little_ahead_of_our_clock_is_kept_as_it_is(
    alerts: Alerts, monkeypatch: pytest.MonkeyPatch
) -> None:
    run(monkeypatch, at(12), at(12, 2))
    run(monkeypatch, at(13, 2), FAILS)
    assert alerts.texts == []

    run(monkeypatch, at(13, 15), FAILS)
    assert alerts.fingerprints == [["status-page-checks-late", at(12, 2).isoformat()]]
