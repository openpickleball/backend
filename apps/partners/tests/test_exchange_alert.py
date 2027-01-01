"""The alert when failed token exchanges jump (issue #945, ADR 0189).
Made-up data only.
"""

import json
import logging
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from celery.schedules import crontab
from django.conf import settings

from apps.operations.collectors import SECURITY_TOTALS
from apps.operations.models import Sample
from apps.partners import tasks
from apps.partners.exchange_alert import check_failed_exchanges
from config import security_counts
from config.logging import JsonFormatter
from config.security_counts import Kind
from config.tests.sentry_client import items

pytestmark = pytest.mark.django_db

NOW = datetime(2026, 3, 9, 12, 24, tzinfo=UTC)
HOUR = timedelta(hours=1)
TWELVE = datetime(2026, 3, 9, 12, tzinfo=UTC)


def _failed(
    at: datetime,
    times: int,
    monkeypatch: pytest.MonkeyPatch,
    reason: str = "invalid_subject_token",
    kind: Kind = Kind.TOKEN_EXCHANGES,
) -> None:
    monkeypatch.setattr(security_counts, "_time", at.timestamp)
    for _ in range(times):
        security_counts.note(kind, reason)


def _usual(at: datetime, value: float) -> None:
    """12 earlier days that each counted ``value`` in the hour of ``at``."""
    Sample.objects.bulk_create(
        Sample(
            metric=SECURITY_TOTALS[Kind.TOKEN_EXCHANGES].name,
            at=at - n * timedelta(days=1),
            value=value,
        )
        for n in range(1, 13)
    )


def _alerts(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]


def test_a_jump_is_one_error_with_counts_and_reasons_only(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _failed(NOW, 25, monkeypatch)
    _failed(NOW, 5, monkeypatch, "invalid_client")

    check_failed_exchanges(NOW)

    assert _alerts(caplog) == [
        "The MCP server's exchange fails far more often than usual: 30 failures in "
        "the hour from 2026-03-09 12:00 UTC, with no usual range yet "
        "(invalid_subject_token 25, invalid_client 5)."
    ]


def test_the_production_log_shows_the_whole_message(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The log's scrubbing hides the word after "token", as it must."""
    _usual(TWELVE, 5)
    _failed(NOW, 30, monkeypatch)

    check_failed_exchanges(NOW)

    [record] = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert json.loads(JsonFormatter().format(record))["message"] == (
        "The MCP server's exchange fails far more often than usual: 30 failures in "
        "the hour from 2026-03-09 12:00 UTC, usually up to 5 "
        "(invalid_subject_token 30)."
    )


def test_fewer_than_30_is_no_jump(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _failed(NOW, 29, monkeypatch)
    _failed(NOW, 50, monkeypatch, "invalid_client", Kind.PARTNER_TOKENS)

    check_failed_exchanges(NOW)

    assert _alerts(caplog) == []


@pytest.mark.parametrize(("count", "alerts"), [(45, 0), (46, 1)])
def test_it_is_a_jump_over_3_times_the_usual(
    count: int,
    alerts: int,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _usual(TWELVE, 15)
    _failed(NOW, count, monkeypatch)

    check_failed_exchanges(NOW)

    assert len(_alerts(caplog)) == alerts


def test_each_hour_is_told_once_and_the_hour_before_is_read_too(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    # After the last check of its own hour.
    _failed(TWELVE - timedelta(minutes=1), 40, monkeypatch)
    check_failed_exchanges(NOW)
    check_failed_exchanges(NOW + timedelta(minutes=15))
    assert len(_alerts(caplog)) == 1
    assert "2026-03-09 11:00 UTC" in _alerts(caplog)[0]

    _failed(NOW, 40, monkeypatch)
    check_failed_exchanges(NOW + timedelta(minutes=30))
    check_failed_exchanges(NOW + HOUR)
    assert len(_alerts(caplog)) == 2
    assert "2026-03-09 12:00 UTC" in _alerts(caplog)[1]


def test_an_older_hour_is_not_read(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _failed(TWELVE - HOUR - timedelta(minutes=1), 40, monkeypatch)

    check_failed_exchanges(NOW)

    assert _alerts(caplog) == []


@pytest.mark.usefixtures("sentry_on")
def test_sentry_gets_one_issue_for_each_hour(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _failed(NOW, 40, monkeypatch)

    check_failed_exchanges(NOW)

    [event] = items("event")
    assert event["fingerprint"] == [
        "token-exchange-failures",
        "2026-03-09T12:00:00+00:00",
    ]


def test_the_task_checks_now(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[datetime] = []
    monkeypatch.setattr(tasks, "check_failed_exchanges", seen.append)

    tasks.check_token_exchange_failures()

    assert len(seen) == 1
    assert seen[0].tzinfo is not None


def test_beat_runs_it_every_15_minutes() -> None:
    entry: dict[str, Any] = settings.CELERY_BEAT_SCHEDULE[
        "check-token-exchange-failures"
    ]

    assert entry["task"] == tasks.check_token_exchange_failures.name
    assert entry["schedule"] == crontab(minute="9-59/15")
    assert entry["options"] == {"expire_seconds": 900}


def test_the_daily_cleanup_deletes_expired_api_tokens(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []

    def fail() -> None:
        calls.append("tokens")
        raise RuntimeError("made up")

    monkeypatch.setattr(
        tasks, "delete_expired_api_tokens", lambda: calls.append("api tokens")
    )
    monkeypatch.setattr(tasks, "clear_expired", fail)

    with pytest.raises(tasks.ClearTokensFailed):
        tasks.clear_expired_tokens()

    # First, and whatever becomes of the rest.
    assert calls == ["api tokens", "tokens"]


def test_a_failed_cleanup_of_api_tokens_stops_nothing_else(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []

    def fail() -> None:
        raise RuntimeError("made up")

    monkeypatch.setattr(tasks, "delete_expired_api_tokens", fail)
    monkeypatch.setattr(tasks, "clear_expired", lambda: calls.append("tokens"))

    with pytest.raises(tasks.ClearTokensFailed, match="RuntimeError"):
        tasks.clear_expired_tokens()

    assert calls == ["tokens"]
