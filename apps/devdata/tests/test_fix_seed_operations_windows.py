"""The made-up operations history also suits hourly, daily, and weekly
metrics, and a second run starts over (#804). Made-up data only."""

import random
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from apps.devdata.operations import seed_operations
from apps.operations import registry
from apps.operations.models import DailySample, Sample
from apps.operations.registry import Cadence
from apps.operations.services import Series, TimeRange, read_series
from apps.operations.tests.registering import (
    make_metric,
    register,
    restored_registry,
)

pytestmark = pytest.mark.django_db

TYPICAL = 100
TIMES = [
    datetime(2026, 12, 27, 0, 1, tzinfo=UTC),
    datetime(2026, 12, 27, 5, 0, tzinfo=UTC),
    datetime(2026, 12, 27, 12, 2, 30, tzinfo=UTC),
    # A Wednesday: the week's row is from Monday, about 3 days before.
    datetime(2026, 12, 23, 20, 0, tzinfo=UTC),
]


@pytest.fixture(autouse=True)
def _empty_registry() -> Iterator[None]:
    with restored_registry(empty=True):
        yield


def _seed(now: datetime, seed: int = 1) -> None:
    seed_operations(now, random.Random(seed))  # noqa: S311 - made-up data, not a secret


def _register(cadence: Cadence, labels: int) -> None:
    names = tuple(f"label{n}" for n in range(labels))
    register(make_metric(cadence=cadence, labels=names, typical=TYPICAL))


def _read(time_range: TimeRange) -> tuple[Series, ...]:
    return read_series(["made_up"], time_range)["made_up"]


@pytest.mark.parametrize("now", TIMES, ids=str)
def test_an_hourly_metric_has_a_spike_in_24_hours(
    now: datetime, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("django.utils.timezone.now", lambda: now)
    _register(Cadence.HOUR, labels=20)
    _seed(now)

    spiking = [
        series.label
        for series in _read(TimeRange.DAY)
        if max(p.value or 0 for p in series.points) >= 3 * TYPICAL
    ]
    # About 1 in 200 single samples is missing, at a spike too.
    assert len(spiking) >= 18


@pytest.mark.parametrize("cadence", [Cadence.DAY, Cadence.WEEK])
@pytest.mark.parametrize("now", TIMES, ids=str)
def test_a_daily_or_weekly_metric_always_has_its_newest_row(
    cadence: Cadence, now: datetime, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("django.utils.timezone.now", lambda: now)
    # Enough that a random miss of 1 in 200 would show.
    _register(cadence, labels=1000)
    _seed(now)

    for series in _read(TimeRange.DAY):
        assert series.has_data, series.label


def _rows() -> tuple[list[Any], list[Any]]:
    samples = Sample.objects.order_by("metric", "label", "at")
    days = DailySample.objects.order_by("metric", "label", "day")
    return (
        list(samples.values_list("metric", "label", "at", "value")),
        list(days.values_list("metric", "label", "day", "last", "samples")),
    )


def test_a_second_run_makes_the_same_history_as_a_first() -> None:
    register(make_metric(typical=TYPICAL))
    register(make_metric("daily", cadence=Cadence.DAY, typical=TYPICAL))
    now = TIMES[2]
    _seed(now, seed=2)
    first = _rows()

    # As if the first run was 9 days earlier, with a worker and a metric
    # that has since left the registry.
    Sample.objects.all().delete()
    DailySample.objects.all().delete()
    register(make_metric("removed", typical=TYPICAL))
    _seed(now - timedelta(days=9), seed=1)
    Sample.objects.create(
        metric="made_up", at=registry.floor(now, timedelta(minutes=5)), value=12345
    )
    registry._collectors.pop()
    _seed(now, seed=2)

    assert _rows() == first
