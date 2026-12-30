"""The size of the engine snapshot says when it was read (#812, ADR 0165: OD19).

The size is from the hourly sample, and the time of the last change is read with
the page. Side by side they read as one: after a first recompute at 12:20 the
page said "empty, last changed 12:20" until 13:00. Made-up data only.
"""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from apps.accounts.tests.factories import UserFactory
from apps.operations import rating_health
from apps.operations.dashboard import View
from apps.operations.models import Sample
from apps.operations.services import TimeRange
from apps.ratings.freshness import rating_freshness

pytestmark = pytest.mark.django_db

NOW = datetime(2026, 3, 11, 12, 40, tzinfo=UTC)
HOUR = datetime(2026, 3, 11, 12, tzinfo=UTC)
READ = "(read in the hour from 12:00 UTC)"


def _fact(
    monkeypatch: pytest.MonkeyPatch, size: int | None, changed: datetime | None
) -> str:
    found = replace(rating_freshness(), last_rating_update_at=changed)
    monkeypatch.setattr(rating_health, "rating_freshness", lambda: found)
    if size is not None:
        Sample.objects.create(metric="engine_snapshot_size", value=size, at=HOUR)
    staff = UserFactory.create(is_staff=True, mfa=True)
    return rating_health.snapshot_text(View(staff, TimeRange.DAY, now=NOW))


def test_the_size_names_the_hour_of_its_read(monkeypatch: pytest.MonkeyPatch) -> None:
    text = _fact(monkeypatch, 2_700_000, NOW - timedelta(minutes=20))

    assert text == (
        f"up to 2.7 MB {READ}, last changed 2026-03-11 12:20 UTC (20\xa0minutes ago)"
    )


def test_a_snapshot_made_after_the_read_is_not_called_empty(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    text = _fact(monkeypatch, 0, NOW - timedelta(minutes=20))

    assert text == (
        "size not known yet, last changed 2026-03-11 12:20 UTC (20\xa0minutes ago)"
    )


def test_a_snapshot_that_was_empty_before_the_read_is_empty(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    text = _fact(monkeypatch, 0, HOUR - timedelta(minutes=20))

    assert text == f"empty {READ}, last changed 2026-03-11 11:40 UTC (1\xa0hour ago)"


def test_without_a_size_or_a_snapshot_there_is_no_time_of_a_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert _fact(monkeypatch, None, HOUR) == (
        "size not known, last changed 2026-03-11 12:00 UTC (40\xa0minutes ago)"
    )
    assert _fact(monkeypatch, 0, None) == "none yet"
