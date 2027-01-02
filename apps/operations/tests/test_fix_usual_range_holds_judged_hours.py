"""What is usual comes from the hours before those that are judged (#816).

The judged hours were part of their own range, so a spike raised the limit it
was compared with. Made-up data only.
"""

from datetime import UTC, datetime, timedelta

import pytest

from apps.accounts.tests.factories import UserFactory
from apps.charts.components import Status
from apps.operations.collectors import SECURITY_TOTALS
from apps.operations.dashboard import View
from apps.operations.models import Sample
from apps.operations.services import TimeRange, read_usual
from apps.operations.tabs import TABS
from config.security_counts import Kind

pytestmark = pytest.mark.django_db

NAME = SECURITY_TOTALS[Kind.FAILED_SIGN_INS].name
# The spike of the day is in the newest finished hour.
NOW = datetime(2026, 3, 9, 12, 2, 30, tzinfo=UTC)
ELEVEN = datetime(2026, 3, 9, 11, tzinfo=UTC)
HOUR = timedelta(hours=1)
DAY = timedelta(days=1)
[TAB] = [tab for tab in TABS if tab.slug == "security"]


def _store(at: datetime, value: float) -> None:
    Sample.objects.create(metric=NAME, label="", at=at, value=value)


@pytest.mark.parametrize("hours_ago", [1, 2, 3])
def test_a_judged_hour_is_not_in_its_own_range(hours_ago: int) -> None:
    at = NOW.replace(minute=0, second=0) - hours_ago * HOUR
    for day in range(1, 10):
        _store(at - day * DAY, 4)
    _store(at, 900)
    assert read_usual([NAME], NOW) == {}

    _store(at - 10 * DAY, 4)
    assert read_usual([NAME], NOW) == {(NAME, at.hour): (4, 4)}


def test_each_hour_of_the_day_keeps_28_days() -> None:
    nine, eight = ELEVEN - 2 * HOUR, ELEVEN - 3 * HOUR
    for at in (nine, eight):
        # The oldest day in the range, and one before it.
        first = 28 if at == nine else 27
        _store(at - first * DAY, 7)
        _store(at - (first + 1) * DAY, 900)
        for day in range(first - 9, first):
            _store(at - day * DAY, 7)

    assert read_usual([NAME], NOW) == {(NAME, 9): (7, 7), (NAME, 8): (7, 7)}


@pytest.mark.parametrize(
    ("history", "warned_days"),
    # A spike is usual once it is in 2 of 10 to 19 days, or 3 of 20 to 28.
    [(10, 2), (17, 2), (18, 3), (28, 3)],
)
def test_a_spike_at_the_same_hour_each_day_becomes_usual(
    history: int, warned_days: int
) -> None:
    superuser = UserFactory.create(is_staff=True, is_superuser=True, mfa=True)
    for day in range(1, history + 1):
        _store(ELEVEN - day * DAY, 4)

    statuses = []
    for day in range(5):
        _store(ELEVEN + day * DAY, 900)
        view = View(superuser, TimeRange.DAY, now=NOW + day * DAY)
        found = TAB.find(view)
        assert found is not None
        statuses.append(found.status)

    assert statuses == [Status.WARNING] * warned_days + [Status.OK] * (5 - warned_days)
