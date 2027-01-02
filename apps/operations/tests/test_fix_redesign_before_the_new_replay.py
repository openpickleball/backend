"""Late ratings point at no redesign before the replay under new parameters has
run (#812, #703).

A release that changes the parameters leaves the loaded config without an engine
snapshot, so every counted match waits. One recompute ends that, however heavy
the updates are. Made-up data only.
"""

from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from django.core.cache import cache
from django.db import connection
from django.test import Client

from apps.accounts.tests.factories import UserFactory
from apps.events.models import EventKind
from apps.events.tests.factories import EventFactory
from apps.matches.tests.factories import raw_update
from apps.operations import rating_health
from apps.operations.dashboard import View
from apps.operations.services import TimeRange
from apps.ratings.freshness import rating_freshness
from apps.ratings.services import recompute_ratings
from apps.ratings.tests.builders import saved_match
from config.celery import HEARTBEAT_CACHE_KEY

pytestmark = pytest.mark.django_db

NOW = datetime(2026, 3, 11, 12, 2, 30, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _world(monkeypatch: pytest.MonkeyPatch, settings: Any) -> Iterator[None]:
    monkeypatch.setattr("django.utils.timezone.now", lambda: NOW)
    settings.OPEN_RATING_DELAY_THRESHOLD_SECONDS = 600
    cache.clear()
    cache.set(HEARTBEAT_CACHE_KEY, NOW - timedelta(minutes=3))
    yield
    cache.clear()


def _ratings_now() -> tuple[str, str]:
    staff = UserFactory.create(is_staff=True, mfa=True)
    rows = rating_health.redesign(View(staff, TimeRange.DAY, now=NOW))["rows"]
    [row] = [row for row in rows if row.title == "Ratings now"]
    return row.now, row.word


def test_late_ratings_without_a_snapshot_of_the_loaded_config_are_not_known() -> None:
    match, _ = saved_match(
        event=EventFactory.create(kind=EventKind.TOURNAMENT),
        played_on=date(2026, 3, 1),
    )
    raw_update(match, created_at=NOW - timedelta(hours=2))
    recompute_ratings()
    with connection.cursor() as cursor:
        cursor.execute(
            "UPDATE ratings_enginesnapshot SET parameter_fingerprint = 'made-up'"
        )
    assert rating_freshness().status == "delayed"

    assert _ratings_now() == ("", "not known")

    recompute_ratings()
    assert _ratings_now() == ("On time", "below")


def test_the_page_names_each_cause_that_is_not_the_load(client: Client) -> None:
    client.force_login(UserFactory.create(is_staff=True, mfa=True))

    html = client.get("/admin/operations/ratings/").content.decode()

    for cause in (
        "while the worker is down",
        "a replay under new parameters has not run",
        "A long replay",
        "until it has caught up",
    ):
        assert cause in html, cause
