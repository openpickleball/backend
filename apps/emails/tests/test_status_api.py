"""The public email status, GET /api/v1/status/email (#605, ADR 0112).

It needs no sign-in, is throttled per client IP only, is never cached,
and holds one field, ``status``. ``delayed`` means a queued email has
waited longer than ``OPEN_EMAIL_DELAY_THRESHOLD_SECONDS``: the email worker
or its queue has stopped. Made-up data only.
"""

import json
from collections.abc import Iterator
from datetime import datetime, timedelta
from typing import Any

import pytest
from django.core.cache import cache
from django.db import connection
from django.test import Client, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.emails.models import QueuedEmail

pytestmark = pytest.mark.django_db

URL = "/api/v1/status/email"
THRESHOLD = 1800


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    cache.clear()
    with override_settings(OPEN_EMAIL_DELAY_THRESHOLD_SECONDS=THRESHOLD):
        yield
    cache.clear()


def _get(**headers: str) -> Any:
    return Client().get(URL, headers=headers)


def _status() -> str:
    response = _get()
    assert response.status_code == 200
    body: dict[str, str] = response.json()
    return body["status"]


def _queued(created_at: datetime) -> QueuedEmail:
    row = QueuedEmail.objects.create(
        template="account/email/made_up",
        from_email="noreply@example.org",
        to="status-recipient@example.org",
        subject="Made-up",
        body="Made-up",
    )
    # created_at is auto_now_add, so set it after the insert.
    QueuedEmail.objects.filter(pk=row.pk).update(created_at=created_at)
    return row


def _ago(seconds: int) -> datetime:
    return timezone.now() - timedelta(seconds=seconds)


# ok


def test_no_queued_email_is_ok() -> None:
    assert _status() == "ok"


def test_a_young_queued_email_is_ok() -> None:
    _queued(_ago(THRESHOLD - 60))

    assert _status() == "ok"


# delayed


def test_a_queued_email_past_the_threshold_is_delayed() -> None:
    _queued(_ago(THRESHOLD + 60))

    assert _status() == "delayed"


def test_one_old_email_among_young_ones_is_delayed() -> None:
    _queued(_ago(10))
    _queued(_ago(THRESHOLD * 3))
    _queued(_ago(20))

    assert _status() == "delayed"


def test_an_email_exactly_at_the_threshold_is_ok(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # As the rating status: delayed only when longer than the threshold.
    now = timezone.now()
    monkeypatch.setattr("apps.emails.status.timezone.now", lambda: now)
    row = _queued(now - timedelta(seconds=THRESHOLD))
    assert _status() == "ok"

    QueuedEmail.objects.filter(pk=row.pk).update(
        created_at=now - timedelta(seconds=THRESHOLD + 1)
    )
    assert _status() == "delayed"


def test_it_is_ok_again_once_the_email_is_gone() -> None:
    row = _queued(_ago(THRESHOLD + 60))
    assert _status() == "delayed"

    row.delete()

    assert _status() == "ok"


def test_a_changed_threshold_applies_on_the_next_request() -> None:
    _queued(_ago(THRESHOLD + 60))
    assert _status() == "delayed"

    with override_settings(OPEN_EMAIL_DELAY_THRESHOLD_SECONDS=THRESHOLD * 2):
        assert _status() == "ok"


# What the response holds


def test_the_response_holds_only_the_status() -> None:
    _queued(_ago(THRESHOLD + 60))

    response = _get()

    assert set(response.json()) == {"status"}
    assert "status-recipient" not in response.content.decode()


def test_the_body_reads_as_the_status_page_matches_it() -> None:
    _queued(_ago(THRESHOLD + 60))

    assert b'"status": "delayed"' in _get().content


def test_the_response_is_never_cached() -> None:
    assert "no-store" in _get()["Cache-Control"]


def test_it_needs_no_sign_in() -> None:
    assert _get().status_code == 200


def test_it_runs_one_query() -> None:
    _queued(_ago(THRESHOLD + 60))

    with CaptureQueriesContext(connection) as queries:
        assert _status() == "delayed"

    assert len(queries.captured_queries) == 1
    assert "emails_queuedemail" in queries.captured_queries[0]["sql"]


# Throttle


@override_settings(
    API_CLIENT_IP_THROTTLE_PER_MINUTE=2, API_CLIENT_IP_THROTTLE_PER_DAY=100
)
def test_it_is_throttled_per_client_ip() -> None:
    first = {"do-connecting-ip": "203.0.113.7"}
    statuses = [_get(**first).status_code for _ in range(3)]

    assert statuses == [200, 200, 429]
    assert _get(**first)["Retry-After"]
    assert _get(**{"do-connecting-ip": "203.0.113.8"}).status_code == 200


# The OpenAPI document


def test_the_document_names_the_operation() -> None:
    from config.api import api

    document = json.loads(json.dumps(api.get_openapi_schema()))
    operation = document["paths"]["/api/v1/status/email"]["get"]

    assert operation["operationId"] == "status_email"
    assert "security" not in operation
    assert "429" in operation["responses"]
