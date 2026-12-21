"""The alert for a stopped status page check timer (#544, ADR 0112).

Beat sends ``config.check_status_page_runs`` every 15 minutes. With
``STATUS_CHECKS_ALERT_ENABLED`` on, it reads the newest Uptime CI runs from
GitHub's public API and logs one error when no check has finished for
over an hour. ``_get`` is the one seam to the network; every test
replaces it or the outbound client. ``test_sentry.py`` checks what
reaches Sentry.
"""

import json
import logging
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta, timezone
from typing import Any

import pytest
import sentry_sdk
from celery.schedules import crontab
from django.conf import settings
from django.core.cache import cache

from apps.outbound_http import client
from apps.outbound_http.client import (
    DestinationRefused,
    FailureReason,
    OutboundHTTPError,
    OutboundRequestFailed,
    OutboundResponse,
    RefusalReason,
    ResponseHeaders,
    ResponseTooLarge,
)
from config import celery_app, status_page_alert
from config.celery import check_status_page_runs
from config.status_page_alert import (
    LAST_CHECK_CACHE_KEY,
    LATE_AFTER,
    RUNS_URL,
    UNREADABLE_SINCE_CACHE_KEY,
    check_runs,
    newest_check,
)
from config.test_runner import _TEST_OVERRIDES
from config.tests.test_settings import LOCAL_DEBUG, PRODUCTION_LIKE, _run

NAME = "STATUS_CHECKS_ALERT_ENABLED"
NOW = datetime(2026, 12, 21, 15, 0, tzinfo=UTC)
MINUTE = timedelta(minutes=1)
LOGGER = "config.status_page_alert"
BODY_MARKER = "made-up-body-text"


def _run_of(
    updated_at: object, status: object = "completed", conclusion: object = "success"
) -> dict[str, object]:
    return {
        "status": status,
        "conclusion": conclusion,
        "created_at": "2026-12-21T00:00:00Z",
        "updated_at": updated_at,
        "display_title": BODY_MARKER,
    }


def _stamp(at: datetime) -> str:
    return at.strftime("%Y-%m-%dT%H:%M:%SZ")


def _body(*runs: object) -> bytes:
    return json.dumps({"total_count": len(runs), "workflow_runs": runs}).encode()


def _response(body: bytes, status: int = 200) -> OutboundResponse:
    return OutboundResponse(status=status, headers=ResponseHeaders({}), body=body)


class FakeGitHub:
    """Answers ``_get``: a response, or an error to raise."""

    def __init__(self) -> None:
        self.answer: OutboundResponse | Exception = _response(_body())
        self.urls: list[str] = []

    def finished(self, at: datetime) -> None:
        self.answer = _response(_body(_run_of(_stamp(at))))

    def get(self, url: str) -> OutboundResponse:
        self.urls.append(url)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


@pytest.fixture(autouse=True)
def github(monkeypatch: pytest.MonkeyPatch) -> FakeGitHub:
    fake = FakeGitHub()
    monkeypatch.setattr(status_page_alert, "_get", fake.get)
    return fake


@pytest.fixture(autouse=True)
def nothing_remembered() -> Iterator[None]:
    keys = [LAST_CHECK_CACHE_KEY, UNREADABLE_SINCE_CACHE_KEY]
    cache.delete_many(keys)
    yield
    cache.delete_many(keys)


@pytest.fixture
def fingerprints() -> Iterator[list[list[str] | None]]:
    """The scope's fingerprint at each error record, as Sentry would read it."""
    seen: list[list[str] | None] = []

    class Spy(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            seen.append(sentry_sdk.get_current_scope()._fingerprint)

    handler = Spy(level=logging.ERROR)
    log = logging.getLogger(LOGGER)
    log.addHandler(handler)
    yield seen
    log.removeHandler(handler)


def _levels(caplog: pytest.LogCaptureFixture) -> list[int]:
    return [r.levelno for r in caplog.records if r.name == LOGGER]


# newest_check ---------------------------------------------------------------


def test_newest_check_takes_the_latest_end_of_a_successful_run() -> None:
    body = _body(
        _run_of("2026-12-21T14:30:00Z"),
        _run_of("2026-12-21T14:50:00Z"),
        _run_of("2026-12-21T14:40:00Z"),
    )

    assert newest_check(body) == datetime(2026, 12, 21, 14, 50, tzinfo=UTC)


@pytest.mark.parametrize(
    ("status", "conclusion"),
    [("completed", "failure"), ("completed", "cancelled"), ("in_progress", None)],
)
def test_a_newer_run_that_did_not_succeed_does_not_count(
    status: str, conclusion: str | None
) -> None:
    body = _body(
        _run_of("2026-12-21T14:50:00Z", status, conclusion),
        _run_of("2026-12-21T14:40:00Z"),
    )

    assert newest_check(body) == datetime(2026, 12, 21, 14, 40, tzinfo=UTC)


def test_newest_check_gives_utc() -> None:
    found = newest_check(_body(_run_of("2026-12-21T09:40:00-05:00")))

    assert found == datetime(2026, 12, 21, 14, 40, tzinfo=UTC)
    assert found.utcoffset() == timedelta(0)


@pytest.mark.parametrize(
    "body",
    [
        b"",
        b"not json",
        b"\xff\xfe\xfa",
        b"[" * 100_000,
        b"null",
        b"[]",
        b'"text"',
        b"{}",
        b'{"workflow_runs": null}',
        b'{"workflow_runs": {"0": 1}}',
        _body(),
        _body(None, 1, "text", []),
        _body({}),
        _body(_run_of(None)),
        _body(_run_of(1797868512)),
        _body(_run_of("yesterday")),
        _body(_run_of("2026-12-21T14:40:00")),
        _body(_run_of("0001-01-01T00:00:00+23:00")),
        _body(_run_of("2026-12-21T14:40:00Z", ["completed"], {"a": 1})),
    ],
)
def test_an_answer_without_a_usable_run_gives_none(body: bytes) -> None:
    assert newest_check(body) is None


def test_a_bad_run_does_not_hide_a_good_one() -> None:
    body = _body(_run_of("2026-12-21T14:50:00"), _run_of("2026-12-21T14:40:00Z"))

    assert newest_check(body) == datetime(2026, 12, 21, 14, 40, tzinfo=UTC)


# check_runs -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("age", "late"),
    [
        (timedelta(0), False),
        (5 * MINUTE, False),
        # The longest gap of the measured day (ADR 0112).
        (timedelta(minutes=49, seconds=18), False),
        (60 * MINUTE, False),
        (timedelta(minutes=60, seconds=1), True),
        (timedelta(days=30), True),
        # GitHub's clock a little ahead of ours.
        (-2 * MINUTE, False),
    ],
)
def test_it_alerts_only_when_the_last_check_is_over_an_hour_old(
    github: FakeGitHub, caplog: pytest.LogCaptureFixture, age: timedelta, late: bool
) -> None:
    github.finished(NOW - age)

    check_runs(NOW)

    assert timedelta(minutes=60) == LATE_AFTER
    assert _levels(caplog) == ([logging.ERROR] if late else [])
    assert github.urls == [RUNS_URL]


def test_the_alert_names_only_the_time_and_the_last_read(
    github: FakeGitHub, caplog: pytest.LogCaptureFixture
) -> None:
    github.finished(datetime(2026, 12, 21, 12, 34, 56, tzinfo=UTC))

    check_runs(NOW)

    [record] = [r for r in caplog.records if r.name == LOGGER]
    assert record.getMessage() == (
        "The status page checks look stopped: no finished check since "
        "2026-12-21 12:34 UTC has succeeded (last read of GitHub: ok)."
    )


def test_one_incident_has_one_fingerprint_and_the_next_has_another(
    github: FakeGitHub, fingerprints: list[list[str]]
) -> None:
    first = NOW - 61 * MINUTE
    github.finished(first)
    check_runs(NOW)
    check_runs(NOW + 15 * MINUTE)
    # GitHub cannot be read during the incident: still the same one.
    github.answer = OutboundRequestFailed(FailureReason.TIMEOUT)
    check_runs(NOW + 30 * MINUTE)
    # The checks come back, then stop again.
    second = NOW + 40 * MINUTE
    github.finished(second)
    check_runs(NOW + 45 * MINUTE)
    check_runs(NOW + 105 * MINUTE)

    assert fingerprints == [
        ["status-page-checks-late", first.isoformat()],
        ["status-page-checks-late", first.isoformat()],
        ["status-page-checks-late", first.isoformat()],
        ["status-page-checks-late", second.isoformat()],
    ]


def test_the_fingerprint_does_not_leak_to_later_events(github: FakeGitHub) -> None:
    before = sentry_sdk.get_current_scope()._fingerprint
    github.finished(NOW - 61 * MINUTE)

    check_runs(NOW)

    assert sentry_sdk.get_current_scope()._fingerprint == before


FAILED_READS: list[tuple[OutboundResponse | Exception, str]] = [
    (OutboundRequestFailed(FailureReason.TIMEOUT), "timeout"),
    (DestinationRefused(RefusalReason.DNS), "dns"),
    (ResponseTooLarge(), "too large"),
    (_response(json.dumps({"message": BODY_MARKER}).encode(), 403), "status 403"),
    (_response(b"", 302), "status 302"),
    (_response(BODY_MARKER.encode()), "no successful run"),
    (_response(_body()), "no successful run"),
    (
        _response(_body(_run_of("2026-12-21T14:59:00Z", "completed", "failure"))),
        "no successful run",
    ),
]


@pytest.mark.parametrize(("answer", "reason"), FAILED_READS)
def test_a_failed_read_warns_and_does_not_alert_by_itself(
    github: FakeGitHub,
    caplog: pytest.LogCaptureFixture,
    answer: OutboundResponse | Exception,
    reason: str,
) -> None:
    github.answer = answer

    check_runs(NOW)

    assert _levels(caplog) == [logging.WARNING]
    assert reason in caplog.text
    assert BODY_MARKER not in caplog.text
    # The count starts here, and is not stored as a check.
    assert cache.get(UNREADABLE_SINCE_CACHE_KEY) == NOW
    assert cache.get(LAST_CHECK_CACHE_KEY) is None


@pytest.mark.parametrize(("answer", "reason"), FAILED_READS)
def test_reads_that_fail_for_over_an_hour_alert(
    github: FakeGitHub,
    caplog: pytest.LogCaptureFixture,
    answer: OutboundResponse | Exception,
    reason: str,
) -> None:
    github.answer = answer

    check_runs(NOW)
    check_runs(NOW + 60 * MINUTE)
    assert logging.ERROR not in _levels(caplog)

    check_runs(NOW + 75 * MINUTE)

    errors = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert len(errors) == 1
    assert "since 2026-12-21 15:00 UTC (last read of GitHub: " in errors[0].getMessage()
    assert reason in errors[0].getMessage()
    assert BODY_MARKER not in caplog.text


def test_a_remembered_check_newer_than_the_answer_counts(
    github: FakeGitHub, caplog: pytest.LogCaptureFixture
) -> None:
    # GitHub's list can lag behind what an earlier read showed.
    cache.set(LAST_CHECK_CACHE_KEY, NOW - 20 * MINUTE)
    github.finished(NOW - 90 * MINUTE)

    check_runs(NOW)

    assert _levels(caplog) == []
    assert cache.get(LAST_CHECK_CACHE_KEY) == NOW - 20 * MINUTE


def test_a_remembered_check_older_than_the_answer_is_replaced(
    github: FakeGitHub, caplog: pytest.LogCaptureFixture
) -> None:
    cache.set(LAST_CHECK_CACHE_KEY, NOW - 90 * MINUTE)
    github.finished(NOW - 5 * MINUTE)

    check_runs(NOW)

    assert _levels(caplog) == []
    assert cache.get(LAST_CHECK_CACHE_KEY) == NOW - 5 * MINUTE


@pytest.mark.parametrize(
    "stored", ["text", 1797868512, datetime(2026, 12, 21, 14, 59), None]
)
def test_a_remembered_value_that_is_no_aware_time_is_ignored(
    github: FakeGitHub, caplog: pytest.LogCaptureFixture, stored: object
) -> None:
    cache.set(LAST_CHECK_CACHE_KEY, stored)
    github.finished(NOW - 61 * MINUTE)

    check_runs(NOW)

    assert _levels(caplog) == [logging.ERROR]


def test_a_time_in_the_future_never_silences_a_later_alert(
    github: FakeGitHub, caplog: pytest.LogCaptureFixture
) -> None:
    github.finished(NOW + timedelta(days=365))
    check_runs(NOW)
    assert cache.get(LAST_CHECK_CACHE_KEY) is None

    github.answer = OutboundRequestFailed(FailureReason.TIMEOUT)
    check_runs(NOW + 61 * MINUTE)

    assert logging.ERROR in _levels(caplog)


class BrokenCache:
    def get(self, key: str) -> Any:
        raise ConnectionError(BODY_MARKER)

    def set(self, key: str, value: Any, timeout: Any = None) -> None:
        raise ConnectionError(BODY_MARKER)


def test_a_broken_cache_does_not_hide_a_late_timer(
    github: FakeGitHub,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(status_page_alert, "cache", BrokenCache())
    github.finished(NOW - 61 * MINUTE)

    check_runs(NOW)

    assert sorted(_levels(caplog)) == [logging.WARNING, logging.WARNING, logging.ERROR]
    assert "ConnectionError" in caplog.text
    assert BODY_MARKER not in caplog.text


def test_a_broken_cache_and_a_failed_read_only_warn(
    github: FakeGitHub,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(status_page_alert, "cache", BrokenCache())
    github.answer = OutboundRequestFailed(FailureReason.TIMEOUT)

    check_runs(NOW)

    assert set(_levels(caplog)) == {logging.WARNING}


def test_every_run_keeps_its_time_for_two_hours(
    github: FakeGitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Longer than LATE_AFTER and a few missed runs, and no more: after a
    # long pause, one failed read must not alert from a time days old.
    stored: dict[str, Any] = {}
    calls: list[tuple[str, Any, Any]] = []

    class Spy:
        def get(self, key: str) -> Any:
            return stored.get(key)

        def set(self, key: str, value: Any, timeout: Any = None) -> None:
            stored[key] = value
            calls.append((key, value, timeout))

        def delete(self, key: str) -> None:
            stored.pop(key, None)

    monkeypatch.setattr(status_page_alert, "cache", Spy())
    failed = OutboundRequestFailed(FailureReason.TIMEOUT)
    github.answer = failed
    check_runs(NOW)
    check_runs(NOW + 15 * MINUTE)
    github.finished(NOW + 20 * MINUTE)
    check_runs(NOW + 30 * MINUTE)
    github.answer = failed
    check_runs(NOW + 45 * MINUTE)

    two_hours = 2 * 60 * 60
    spell = (UNREADABLE_SINCE_CACHE_KEY, NOW, two_hours)
    known = (LAST_CHECK_CACHE_KEY, NOW + 20 * MINUTE, two_hours)
    assert calls == [spell, spell, known, known]
    assert stored == {LAST_CHECK_CACHE_KEY: NOW + 20 * MINUTE}


# The request ----------------------------------------------------------------


def test_the_request_goes_through_the_outbound_client_without_a_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.undo()
    sent: list[tuple[str, str, dict[str, str]]] = []

    def request(
        method: str, url: str, *, headers: dict[str, str], **options: Any
    ) -> OutboundResponse:
        assert options == {}
        # The client's own rules take these headers and this URL.
        client._check_request_headers(headers)
        client.validate_url(url)
        sent.append((method, url, headers))
        return _response(b"")

    monkeypatch.setattr(client, "request", request)

    status_page_alert._get(RUNS_URL)

    assert sent == [
        (
            "GET",
            "https://api.github.com/repos/openpickleball/status/actions/workflows/"
            "uptime.yml/runs?per_page=10",
            {
                "Accept": "application/vnd.github+json",
                "User-Agent": "open-backend",
                "X-GitHub-Api-Version": "2022-11-28",
            },
        )
    ]


def test_an_error_of_the_outbound_client_is_a_failed_read(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.undo()

    def request(*args: Any, **options: Any) -> OutboundResponse:
        raise OutboundHTTPError

    monkeypatch.setattr(client, "request", request)

    check_runs(NOW)

    assert _levels(caplog) == [logging.WARNING]


# The task -------------------------------------------------------------------


def test_the_task_has_its_name_queue_and_time_limits() -> None:
    assert check_status_page_runs.name == "config.check_status_page_runs"
    assert celery_app.tasks["config.check_status_page_runs"] == check_status_page_runs
    route = celery_app.amqp.router.route({}, "config.check_status_page_runs")
    assert route["queue"].name == "default"
    assert check_status_page_runs.soft_time_limit == 45
    assert check_status_page_runs.time_limit == 60


def test_beat_sends_it_every_fifteen_minutes() -> None:
    entry = settings.CELERY_BEAT_SCHEDULE["check-status-page-runs"]

    assert entry == {
        "task": "config.check_status_page_runs",
        "schedule": crontab(minute="7-59/15"),
        "options": {"expire_seconds": 900},
    }


def test_the_task_does_nothing_while_the_setting_is_off(
    github: FakeGitHub, caplog: pytest.LogCaptureFixture
) -> None:
    github.finished(NOW - timedelta(days=30))

    assert check_status_page_runs.delay().get() is None

    assert github.urls == []
    assert _levels(caplog) == []
    assert cache.get(LAST_CHECK_CACHE_KEY) is None


def test_the_task_checks_against_the_current_time_when_on(
    github: FakeGitHub, caplog: pytest.LogCaptureFixture, settings: Any
) -> None:
    settings.STATUS_CHECKS_ALERT_ENABLED = True
    # Another zone on this machine must not shift the comparison.
    zone = timezone(timedelta(hours=-5))
    github.finished((datetime.now(zone) - 59 * MINUTE).astimezone(UTC))
    assert check_status_page_runs.delay().get() is None
    assert _levels(caplog) == []

    cache.delete(LAST_CHECK_CACHE_KEY)
    github.finished(datetime.now(UTC) - 61 * MINUTE)
    assert check_status_page_runs.delay().get() is None

    assert _levels(caplog) == [logging.ERROR]
    assert github.urls == [RUNS_URL, RUNS_URL]


# The setting ----------------------------------------------------------------

PRINT = f"from django.conf import settings; print(settings.{NAME})"


def _value(env: dict[str, str]) -> str:
    result = _run(["-c", PRINT], env)
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


@pytest.mark.parametrize("base", [LOCAL_DEBUG, PRODUCTION_LIKE], ids=["debug", "live"])
def test_it_is_off_unless_turned_on(base: dict[str, str]) -> None:
    assert _value(base) == "False"
    assert _value({**base, NAME: ""}) == "False"
    assert _value({**base, NAME: "true"}) == "True"


def test_tests_run_with_it_off_whatever_the_environment_says() -> None:
    assert _TEST_OVERRIDES[NAME] is False
    assert settings.STATUS_CHECKS_ALERT_ENABLED is False
