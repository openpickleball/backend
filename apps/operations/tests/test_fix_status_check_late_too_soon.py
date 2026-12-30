"""The Release tab warned about the status page checks while they ran as
usual (#817). Made-up data only."""

from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import pytest
from django.core.cache import cache
from django.utils import timezone

from apps.accounts.tests.factories import UserFactory
from apps.charts.components import Status
from apps.operations.dashboard import Finding, View
from apps.operations.services import TimeRange
from apps.operations.tabs import TABS
from config.status_page_alert import LAST_CHECK_CACHE_KEY

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _alert_on(settings: Any) -> Iterator[None]:
    settings.SENTRY_RELEASE = None
    settings.STATUS_CHECKS_ALERT_ENABLED = True
    cache.clear()
    yield
    cache.clear()


def _find() -> Finding | None:
    [tab] = [tab for tab in TABS if tab.slug == "release"]
    return tab.find(View(UserFactory.create(is_staff=True), TimeRange.DAY))


@pytest.mark.parametrize("minutes", [64, 88])
def test_a_check_that_the_alert_would_not_report_yet_is_ok(minutes: int) -> None:
    """The task stores the time every 15 minutes. A check that was 49 minutes
    old then is 64 before the next run, and one run may be missed."""
    cache.set(LAST_CHECK_CACHE_KEY, timezone.now() - timedelta(minutes=minutes))

    found = _find()

    assert found is not None
    assert found.status is Status.OK
