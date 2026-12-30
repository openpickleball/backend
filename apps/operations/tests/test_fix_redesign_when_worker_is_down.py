"""Late ratings point at a redesign only while the worker runs (#812, #703).

A worker that is down makes the ratings late too, and that says nothing about
how heavy the updates are. Made-up data only.
"""

from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from django.core.cache import cache

from apps.accounts.tests.factories import UserFactory
from apps.operations import rating_health
from apps.operations.dashboard import View
from apps.operations.services import TimeRange
from apps.ratings.models import RatingReplayRequest, ReplayReason
from apps.ratings.services import recompute_ratings
from config import operations
from config.celery import HEARTBEAT_CACHE_KEY

pytestmark = pytest.mark.django_db

NOW = datetime(2026, 3, 11, 12, 2, 30, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _world(monkeypatch: pytest.MonkeyPatch, settings: Any) -> Iterator[None]:
    monkeypatch.setattr("django.utils.timezone.now", lambda: NOW)
    settings.OPEN_RATING_DELAY_THRESHOLD_SECONDS = 600
    cache.clear()
    yield
    cache.clear()


def _delay_the_ratings() -> None:
    request = RatingReplayRequest.objects.create(
        earliest_date=date(2026, 3, 1), reason=ReplayReason.VOID
    )
    RatingReplayRequest.objects.filter(pk=request.pk).update(
        created_at=NOW - timedelta(hours=2)
    )


def _ratings_now() -> tuple[str, str]:
    staff = UserFactory.create(is_staff=True, mfa=True)
    rows = rating_health.redesign(View(staff, TimeRange.DAY, now=NOW))["rows"]
    [row] = [row for row in rows if row.title == "Ratings now"]
    return row.now, row.word


def test_late_ratings_with_a_running_worker_reach_the_point() -> None:
    # The loaded parameters have a snapshot.
    recompute_ratings()
    _delay_the_ratings()
    cache.set(HEARTBEAT_CACHE_KEY, NOW - timedelta(minutes=15))

    assert _ratings_now() == ("Delayed", "reached")


def test_late_ratings_with_a_late_heartbeat_are_not_known() -> None:
    _delay_the_ratings()
    cache.set(HEARTBEAT_CACHE_KEY, NOW - timedelta(minutes=15, seconds=1))

    assert _ratings_now() == ("", "not known")


def test_late_ratings_without_a_heartbeat_are_not_known() -> None:
    _delay_the_ratings()

    assert _ratings_now() == ("", "not known")


def test_late_ratings_with_a_heartbeat_that_cannot_be_read_are_not_known(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail() -> object:
        raise ConnectionError("made-up host")

    _delay_the_ratings()
    monkeypatch.setattr(operations, "_read_heartbeat", fail)

    assert _ratings_now() == ("", "not known")


def test_the_page_names_the_condition(client: Any) -> None:
    client.force_login(UserFactory.create(is_staff=True, mfa=True))

    html = client.get("/admin/operations/ratings/").content.decode()

    assert "Late ratings count only while the worker heartbeat is recent" in html
