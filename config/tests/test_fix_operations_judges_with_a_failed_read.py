"""One failed read hid a problem that another read had proved (#806).

Made-up data only.
"""

from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import pytest
from django.core.cache import cache
from django.utils import timezone

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.charts.components import Status
from apps.operations.dashboard import Finding, View
from apps.operations.models import Sample
from apps.operations.services import TimeRange
from apps.operations.tabs import TABS
from config import operations
from config.celery import HEARTBEAT_CACHE_KEY

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _clean_cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


def _find(slug: str) -> Finding:
    user: User = UserFactory.create(is_staff=True, is_superuser=True)
    [tab] = [tab for tab in TABS if tab.slug == slug]
    found = tab.find(View(user, TimeRange.DAY))
    assert found is not None
    return found


def _down(*args: Any) -> Any:
    raise ConnectionError("made-up host and port")


def _heartbeat(minutes: int) -> None:
    cache.set(HEARTBEAT_CACHE_KEY, timezone.now() - timedelta(minutes=minutes))


def _waiting(value: int) -> None:
    now = timezone.now()
    Sample.objects.create(metric="queue_length", label="email", at=now, value=value)


def test_a_late_heartbeat_shows_when_the_samples_cannot_be_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _heartbeat(40)
    monkeypatch.setattr("apps.operations.services.read_latest", _down)

    found = _find("tasks")

    assert found.status is Status.PROBLEM
    assert "heartbeat" in found.reason


def test_a_missing_heartbeat_shows_when_the_samples_cannot_be_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("apps.operations.services.read_latest", _down)

    found = _find("tasks")

    assert found.status is Status.WARNING
    assert "heartbeat" in found.reason


@pytest.mark.parametrize(
    ("value", "status"), [(1000, Status.PROBLEM), (100, Status.WARNING)]
)
def test_a_long_queue_shows_when_the_heartbeat_cannot_be_read(
    monkeypatch: pytest.MonkeyPatch, value: int, status: Status
) -> None:
    _waiting(value)
    monkeypatch.setattr(operations, "_read_heartbeat", _down)

    found = _find("tasks")

    assert found.status is status
    assert "email" in found.reason


@pytest.mark.parametrize(
    ("late", "broken", "word", "other"),
    [("email", "webhook", "Emails", "ebhook"), ("webhook", "email", "Webhook", "mail")],
)
def test_the_late_one_shows_when_the_other_status_cannot_be_read(
    monkeypatch: pytest.MonkeyPatch, late: str, broken: str, word: str, other: str
) -> None:
    monkeypatch.setattr(
        f"apps.operations.delivery_health.{late}_status", lambda: "delayed"
    )
    monkeypatch.setattr(f"apps.operations.delivery_health.{broken}_status", _down)

    found = _find("delivery")

    assert found.status is Status.PROBLEM
    assert word in found.reason
    assert other not in found.reason


def test_nothing_wrong_and_a_failed_read_is_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _heartbeat(3)
    monkeypatch.setattr("apps.operations.services.read_latest", _down)
    monkeypatch.setattr("apps.operations.delivery_health.webhook_status", _down)

    assert _find("tasks").status is Status.UNAVAILABLE
    assert _find("delivery").status is Status.UNAVAILABLE
