"""A series with no samples yesterday shows a gap, before and after the
daily roll-up (#804, ADR 0165 OD21). Made-up data only."""

from datetime import UTC, date, datetime

import pytest

from apps.operations.models import Sample
from apps.operations.services import TimeRange, read_series, roll_up
from apps.operations.tests.registering import make_metric, register

pytestmark = pytest.mark.django_db

YESTERDAY = date(2026, 12, 26)


@pytest.fixture(autouse=True)
def _one_series_stopped_yesterday(db: None, empty_registry: None) -> None:
    register(make_metric("working"))
    register(make_metric("stopped"))
    for name, days in (("working", (25, 26)), ("stopped", (25,))):
        for day in days:
            at = datetime(2026, 12, day, 9, tzinfo=UTC)
            Sample.objects.create(metric=name, at=at, value=1)
    # The roll-up of the 25th.
    roll_up(datetime(2026, 12, 26, 0, 27, tzinfo=UTC))


def _newest(
    name: str, now: datetime, monkeypatch: pytest.MonkeyPatch
) -> tuple[date, float | None]:
    monkeypatch.setattr("django.utils.timezone.now", lambda: now)
    # Asked for alone, so the answer cannot rest on the other metric.
    [series] = read_series([name], TimeRange.YEAR)[name]
    point = series.points[-1]
    return point.at.date(), point.value


@pytest.mark.parametrize(("name", "value"), [("working", 1), ("stopped", None)])
def test_before_the_roll_up_yesterday_comes_from_its_samples(
    name: str, value: float | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime(2026, 12, 27, 0, 10, tzinfo=UTC)
    assert _newest(name, now, monkeypatch) == (YESTERDAY, value)


@pytest.mark.parametrize(("name", "value"), [("working", 1), ("stopped", None)])
def test_after_the_roll_up_a_series_with_no_samples_yesterday_has_a_gap(
    name: str, value: float | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    roll_up(datetime(2026, 12, 27, 0, 27, tzinfo=UTC))
    now = datetime(2026, 12, 27, 12, 0, tzinfo=UTC)
    assert _newest(name, now, monkeypatch) == (YESTERDAY, value)
