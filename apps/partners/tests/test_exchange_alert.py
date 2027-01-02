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
from django.core.cache import cache

from apps.operations.collectors import SECURITY_TOTALS
from apps.operations.models import Sample
from apps.partners import exchange_alert, tasks
from apps.partners.exchange_alert import check_failed_exchanges
from apps.partners.tests.exchange_flow import send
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


FAILURES = SECURITY_TOTALS[Kind.TOKEN_EXCHANGES].name
CALLERS = "security_exchange_callers"


@pytest.fixture(autouse=True)
def _a_cache_of_its_own() -> None:
    cache.clear()


def _strangers(
    at: datetime, times: int, monkeypatch: pytest.MonkeyPatch, settings: Any
) -> None:
    """Requests without the server's secret, as any stranger can send."""
    settings.OAUTH_TOKEN_THROTTLE_PER_MINUTE = 1000
    monkeypatch.setattr(security_counts, "_time", at.timestamp)
    for _ in range(times):
        assert send("", None).status_code == 401


def _usual(at: datetime, value: float, metric: str = FAILURES) -> None:
    """12 earlier days that each counted ``value`` in the hour of ``at``."""
    Sample.objects.bulk_create(
        Sample(
            metric=metric,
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
    _failed(NOW, 30, monkeypatch)

    check_failed_exchanges(NOW)

    assert _alerts(caplog) == [
        "The MCP server's exchange fails far more often than usual: 30 failures in "
        "the hour from 2026-03-09 12:00 UTC, with no usual range yet "
        "(invalid_subject_token 30)."
    ]


def test_requests_that_open_does_not_know_are_an_error_of_their_own(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _failed(NOW, 25, monkeypatch, "invalid_request")
    _failed(NOW, 5, monkeypatch, "unsupported_grant_type")

    check_failed_exchanges(NOW)
    check_failed_exchanges(NOW + timedelta(minutes=15))

    [record] = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert json.loads(JsonFormatter().format(record))["message"] == (
        "The MCP server's exchange gets requests that OPEN does not know: 30 in "
        "the hour from 2026-03-09 12:00 UTC, where none are usual (invalid_request 25, unsupported_grant_type 5)."
    )


def test_junk_never_hides_the_requests_that_need_the_secret(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Junk came first in the hour, and comes each day."""
    _usual(TWELVE, 1000)
    _failed(NOW, 3001, monkeypatch)
    check_failed_exchanges(NOW)
    assert len(_alerts(caplog)) == 1

    _failed(NOW, 30, monkeypatch, "invalid_request")
    check_failed_exchanges(NOW + timedelta(minutes=15))

    assert len(_alerts(caplog)) == 2
    assert "(invalid_request 30)" in _alerts(caplog)[1]


def test_every_failure_with_the_secret_is_in_one_alert() -> None:
    alerts = [a for a in exchange_alert._ALERTS if a.kind is Kind.TOKEN_EXCHANGES]

    reasons = [reason for alert in alerts for reason in alert.reasons]

    assert sorted(reasons) == sorted(security_counts.REASONS[Kind.TOKEN_EXCHANGES])


def test_a_jump_of_strangers_is_an_error_of_its_own(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, settings: Any
) -> None:
    _strangers(NOW, 30, monkeypatch, settings)

    check_failed_exchanges(NOW)
    check_failed_exchanges(NOW + timedelta(minutes=15))

    [record] = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert json.loads(JsonFormatter().format(record))["message"] == (
        "Calls to the MCP server's exchange without its secret are far more frequent "
        "than usual: 30 in the hour from 2026-03-09 12:00 UTC, with no usual range yet."
    )


@pytest.mark.parametrize("strangers_first", [True, False])
def test_a_jump_of_one_kind_never_silences_the_other(
    strangers_first: bool,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    settings: Any,
) -> None:
    def strangers() -> None:
        _strangers(NOW, 30, monkeypatch, settings)

    def failures() -> None:
        _failed(NOW, 500, monkeypatch)

    steps = [strangers, failures] if strangers_first else [failures, strangers]
    for number, step in enumerate(steps, 1):
        step()
        check_failed_exchanges(NOW + number * timedelta(minutes=15))
        assert len(_alerts(caplog)) == number

    assert sum("fails far more often" in alert for alert in _alerts(caplog)) == 1


def test_steady_strangers_never_raise_the_line_of_the_failures(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, settings: Any
) -> None:
    _usual(TWELVE, 1000, CALLERS)
    _failed(NOW, 30, monkeypatch)
    _strangers(NOW, 40, monkeypatch, settings)

    check_failed_exchanges(NOW)

    [alert] = _alerts(caplog)
    assert "(invalid_subject_token 30)" in alert


def test_steady_failures_never_raise_the_line_of_the_strangers(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, settings: Any
) -> None:
    _usual(TWELVE, 1000)
    _failed(NOW, 40, monkeypatch)
    _strangers(NOW, 30, monkeypatch, settings)

    check_failed_exchanges(NOW)

    [alert] = _alerts(caplog)
    assert "without its secret" in alert


def test_parts_of_a_jump_are_none(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, settings: Any
) -> None:
    _failed(NOW, 29, monkeypatch)
    _failed(NOW, 29, monkeypatch, "invalid_request")
    _strangers(NOW, 29, monkeypatch, settings)

    check_failed_exchanges(NOW)

    assert _alerts(caplog) == []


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
def test_sentry_gets_one_issue_for_each_alert_and_hour(
    monkeypatch: pytest.MonkeyPatch, settings: Any
) -> None:
    _failed(NOW, 40, monkeypatch)
    _failed(NOW, 40, monkeypatch, "invalid_request")
    _strangers(NOW, 40, monkeypatch, settings)

    check_failed_exchanges(NOW)

    assert sorted(event["fingerprint"] for event in items("event")) == [
        ["token-exchange-callers", "2026-03-09T12:00:00+00:00"],
        ["token-exchange-failures", "2026-03-09T12:00:00+00:00"],
        ["token-exchange-requests", "2026-03-09T12:00:00+00:00"],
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
