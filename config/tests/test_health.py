"""Tests for the liveness and readiness health checks (issue #6)."""

import logging
import time
from collections.abc import Callable
from typing import Any
from unittest import mock

import pytest
from django.core.cache import cache, caches
from django.db import OperationalError, connections
from django.test import Client
from pytest_django.fixtures import Settings

from apps.operations import releases
from apps.operations.models import ReleaseMarker
from config import health

LIVE_URL = "/api/v1/health/live"
READY_URL = "/api/v1/health/ready"

DB_ERROR = 'connection to server at "db.internal" (10.0.0.5) failed'
CACHE_ERROR = "Error connecting to cache.internal:6379"


def _raise(exc: Exception) -> Callable[..., Any]:
    def raiser(*args: Any, **kwargs: Any) -> Any:
        raise exc

    return raiser


@pytest.fixture
def database_down(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make the default connection fail to open a cursor."""
    monkeypatch.setattr(
        connections["default"], "cursor", _raise(OperationalError(DB_ERROR))
    )


@pytest.fixture
def cache_down() -> Any:
    """Make every write to the default cache fail."""
    with mock.patch(
        "config.health.cache.set", side_effect=ConnectionError(CACHE_ERROR)
    ) as patched:
        yield patched


def test_live_returns_ok(client: Client) -> None:
    # No db mark: any database access fails the test under pytest-django.
    with (
        mock.patch.object(cache, "get", side_effect=AssertionError("cache used")),
        mock.patch.object(cache, "set", side_effect=AssertionError("cache used")),
    ):
        response = client.get(LIVE_URL)

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_live_ok_when_database_down(client: Client, database_down: None) -> None:
    response = client.get(LIVE_URL)

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


@pytest.mark.django_db
def test_ready_ok(client: Client) -> None:
    response = client.get(READY_URL)

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


@pytest.mark.django_db
def test_ready_503_when_database_down(client: Client, database_down: None) -> None:
    response = client.get(READY_URL)

    assert response.status_code == 503
    assert response.json() == {"status": "unavailable"}
    body = response.content.decode()
    for secret in ("db.internal", "10.0.0.5", "OperationalError"):
        assert secret not in body


@pytest.mark.django_db
def test_ready_503_when_cache_down(client: Client, cache_down: Any) -> None:
    response = client.get(READY_URL)

    assert response.status_code == 503
    assert response.json() == {"status": "unavailable"}
    body = response.content.decode()
    for secret in ("cache.internal", "6379", "ConnectionError"):
        assert secret not in body


@pytest.mark.django_db
def test_ready_503_when_cache_stores_nothing(
    client: Client, settings: Settings
) -> None:
    settings.CACHES = {
        "default": {"BACKEND": "django.core.cache.backends.dummy.DummyCache"}
    }

    response = client.get(READY_URL)

    assert response.status_code == 503
    assert response.json() == {"status": "unavailable"}


@pytest.mark.django_db
def test_ready_503_when_both_down(
    client: Client, database_down: None, cache_down: Any
) -> None:
    response = client.get(READY_URL)

    assert response.status_code == 503
    assert response.json() == {"status": "unavailable"}


@pytest.mark.django_db
def test_ready_cache_key_is_removed(client: Client) -> None:
    response = client.get(READY_URL)

    assert response.status_code == 200
    store = caches["default"]._cache  # type: ignore[attr-defined]
    assert not [key for key in store if "health:ready:" in key]


@pytest.mark.django_db
def test_responses_have_only_status_fields(client: Client) -> None:
    live = client.get(LIVE_URL).json()
    ready = client.get(READY_URL).json()

    assert set(live) == {"status"}
    assert set(ready) == {"status"}


@pytest.mark.django_db
def test_no_auth_required() -> None:
    anonymous = Client()

    assert anonymous.get(LIVE_URL).status_code == 200
    assert anonymous.get(READY_URL).status_code == 200


@pytest.mark.django_db
def test_never_cached(client: Client) -> None:
    for url in (LIVE_URL, READY_URL):
        response = client.get(url)

        assert "no-store" in response["Cache-Control"]


@pytest.mark.django_db
def test_never_cached_when_not_ready(client: Client, database_down: None) -> None:
    response = client.get(READY_URL)

    assert response.status_code == 503
    assert "no-store" in response["Cache-Control"]


def test_openapi_documents_health(client: Client) -> None:
    document = client.get("/api/v1/openapi.json").json()
    paths = document["paths"]

    live = paths["/api/v1/health/live"]["get"]
    ready = paths["/api/v1/health/ready"]["get"]

    assert live["operationId"] == "health_live"
    assert ready["operationId"] == "health_ready"
    assert live["tags"] == ["health"]
    assert ready["tags"] == ["health"]
    assert set(live["responses"]) == {"200"}
    assert set(ready["responses"]) == {"200", "503"}

    def schema_of(operation: dict[str, Any], code: str) -> Any:
        return operation["responses"][code]["content"]["application/json"]["schema"]

    assert schema_of(ready, "200") == schema_of(ready, "503")


@pytest.mark.django_db
def test_failure_logged_without_detail(
    client: Client, database_down: None, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING, logger="config.health"):
        client.get(READY_URL)

    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    messages = [r.getMessage() for r in warnings]
    assert any("database" in m and "OperationalError" in m for m in messages)
    assert all("db.internal" not in m for m in messages)
    assert "db.internal" not in caplog.text


@pytest.mark.django_db
def test_cache_failure_logged_by_name(
    client: Client, cache_down: Any, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING, logger="config.health"):
        client.get(READY_URL)

    messages = [r.getMessage() for r in caplog.records]
    assert any("cache" in m and "ConnectionError" in m for m in messages)
    assert "cache.internal" not in caplog.text


@pytest.mark.django_db
def test_both_failures_logged_when_both_down(
    client: Client,
    database_down: None,
    cache_down: Any,
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.WARNING, logger="config.health"):
        response = client.get(READY_URL)

    assert response.json() == {"status": "unavailable"}
    messages = [r.getMessage() for r in caplog.records]
    assert any("check database failed" in m for m in messages)
    assert any("check cache failed" in m for m in messages)


@pytest.mark.django_db
@pytest.mark.parametrize("down", ["database_down", "cache_down"])
def test_failed_response_names_no_dependency(
    client: Client, down: str, request: pytest.FixtureRequest
) -> None:
    request.getfixturevalue(down)

    response = client.get(READY_URL)

    assert response.status_code == 503
    body = response.content.decode()
    assert response.json() == {"status": "unavailable"}
    for word in ("checks", "database", "cache", "fail"):
        assert word not in body


def test_openapi_ready_schema_has_only_status(client: Client) -> None:
    document = client.get("/api/v1/openapi.json").json()
    schemas = document["components"]["schemas"]

    assert set(schemas["ReadyOut"]["properties"]) == {"status"}
    assert "ReadyChecks" not in schemas


# The readiness database bound (issue #66, ADR 0088)

# Answers 1 only while the check's statement timeout is in force.
TIMEOUT_IS_SET_QUERY = (
    "SELECT CASE WHEN current_setting('statement_timeout') = '2s' THEN 1 ELSE 0 END"
)


def _statement_timeout() -> str:
    with connections["default"].cursor() as cursor:
        cursor.execute("SHOW statement_timeout")
        row = cursor.fetchone()
    assert row is not None
    return str(row[0])


@pytest.mark.django_db
def test_ready_database_query_runs_under_the_statement_timeout(
    client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(health, "_READY_QUERY", TIMEOUT_IS_SET_QUERY)

    response = client.get(READY_URL)

    assert health.READY_DATABASE_TIMEOUT_MS == 2000
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


@pytest.mark.django_db
def test_ready_503_when_database_query_outlasts_the_bound(
    client: Client,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(health, "READY_DATABASE_TIMEOUT_MS", 100)
    monkeypatch.setattr(health, "_READY_QUERY", "SELECT 1 FROM pg_sleep(5)")

    with caplog.at_level(logging.WARNING, logger="config.health"):
        started = time.monotonic()
        response = client.get(READY_URL)
        elapsed = time.monotonic() - started

    assert response.status_code == 503
    assert response.json() == {"status": "unavailable"}
    assert elapsed < 3
    assert "QueryCanceled" in caplog.text
    assert "canceling statement" not in caplog.text
    assert "QueryCanceled" not in response.content.decode()


@pytest.mark.django_db(transaction=True)
def test_ready_statement_timeout_does_not_outlast_the_check(
    client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(health, "_READY_QUERY", TIMEOUT_IS_SET_QUERY)
    before = _statement_timeout()

    response = client.get(READY_URL)

    assert response.status_code == 200
    assert before != "2s"
    assert _statement_timeout() == before


# The release of the web (#817)


@pytest.fixture
def release(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> str:
    """A process that has not reported its release yet."""
    monkeypatch.setattr(releases, "_compared", {})
    monkeypatch.setattr(releases, "_not_before", {})
    value = "a1" * 20
    settings.SENTRY_RELEASE = value
    return value


@pytest.mark.django_db
def test_the_first_ready_answer_stores_the_release(
    client: Client, release: str
) -> None:
    client.get(LIVE_URL)
    assert not ReleaseMarker.objects.exists()

    for _ in range(2):
        assert client.get(READY_URL).status_code == 200

    row = ReleaseMarker.objects.get()
    assert (row.kind, row.value) == ("web", release)


@pytest.mark.django_db
def test_a_process_that_is_not_ready_stores_no_release(
    client: Client, release: str, cache_down: Any
) -> None:
    assert client.get(READY_URL).status_code == 503

    assert not ReleaseMarker.objects.exists()


@pytest.mark.django_db
def test_a_release_that_cannot_be_stored_leaves_the_answer(
    client: Client,
    release: str,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    calls: list[str] = []

    def fail(kind: str, value: str, *, first: bool) -> bool:
        calls.append(kind)
        raise OperationalError(DB_ERROR)

    monkeypatch.setattr(releases, "_store_change", fail)

    for _ in range(3):
        response = client.get(READY_URL)
        assert (response.status_code, response.json()) == (200, {"status": "ok"})

    # A slow database is not asked again at each probe.
    assert calls == ["web"]
    assert "db.internal" not in caplog.text
