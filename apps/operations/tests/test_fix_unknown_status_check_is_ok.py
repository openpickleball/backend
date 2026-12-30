"""The Release tab said OK once the time of the last status page check had
left the cache, 2 hours after the task stopped (#817). Made-up data only."""

from collections.abc import Iterator
from typing import Any

import pytest
from django.core.cache import cache

from apps.accounts.tests.factories import UserFactory
from apps.charts.components import Status
from apps.operations.dashboard import Finding, Runbook, View
from apps.operations.services import TimeRange
from apps.operations.tabs import TABS

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _no_known_check(settings: Any) -> Iterator[None]:
    settings.SENTRY_RELEASE = None
    settings.STATUS_CHECKS_ALERT_ENABLED = True
    cache.clear()
    yield
    cache.clear()


def test_no_known_check_is_a_warning_while_the_alert_is_on() -> None:
    [tab] = [tab for tab in TABS if tab.slug == "release"]

    found = tab.find(View(UserFactory.create(is_staff=True), TimeRange.DAY))

    assert found == Finding(
        Status.WARNING,
        "OPEN knows of no recent successful status page check.",
        Runbook.STATUS_CHECKS,
    )
