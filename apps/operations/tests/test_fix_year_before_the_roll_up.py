"""Yesterday is not a false gap before the daily roll-up has run (#804, ADR 0165
OD21). Made-up data only."""

from datetime import UTC, date, datetime, timedelta

import pytest

from apps.operations.models import DailySample, Sample
from apps.operations.registry import Cadence
from apps.operations.services import Series, TimeRange, read_series
from apps.operations.tests.registering import make_metric, register

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("empty_registry")]

# The roll-up of the 26th runs at 00:27.
NOW = datetime(2026, 12, 27, 0, 10, tzinfo=UTC)
YESTERDAY = date(2026, 12, 26)


@pytest.fixture(autouse=True)
def _clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("django.utils.timezone.now", lambda: NOW)


def _row(day: date) -> None:
    DailySample.objects.create(
        metric="made_up", day=day, minimum=1, average=1, maximum=1, last=1, samples=288
    )


def _sample(day: date, value: float) -> None:
    at = datetime(day.year, day.month, day.day, 9, tzinfo=UTC)
    Sample.objects.create(metric="made_up", at=at, value=value)


def _year() -> Series:
    [series] = read_series(["made_up"], TimeRange.YEAR)["made_up"]
    return series


@pytest.mark.parametrize("cadence", [Cadence.FIVE_MINUTES, Cadence.HOUR])
def test_yesterday_comes_from_its_samples_until_it_is_rolled_up(
    cadence: Cadence,
) -> None:
    register(make_metric(cadence=cadence))
    _row(YESTERDAY - timedelta(days=1))
    _sample(YESTERDAY, 2)

    newest = _year().points[-1]
    assert (newest.at.date(), newest.value) == (YESTERDAY, 2)

    _row(YESTERDAY)
    newest = _year().points[-1]
    assert (newest.at.date(), newest.value) == (YESTERDAY, 1)


def test_an_earlier_day_with_no_samples_stays_a_gap() -> None:
    register(make_metric())
    _row(YESTERDAY - timedelta(days=2))
    _sample(YESTERDAY, 2)

    newest = [(point.at.date(), point.value) for point in _year().points[-3:]]
    assert newest == [
        (YESTERDAY - timedelta(days=2), 1),
        (YESTERDAY - timedelta(days=1), None),
        (YESTERDAY, 2),
    ]


def test_a_daily_metrics_missing_yesterday_is_a_gap() -> None:
    """It stores its own row during the day, so no roll-up is awaited."""
    register(make_metric(cadence=Cadence.DAY))
    _row(YESTERDAY - timedelta(days=1))

    newest = _year().points[-1]
    assert (newest.at.date(), newest.value) == (YESTERDAY, None)
