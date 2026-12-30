"""The made-up operations history of ``seed_dev_data`` (#804, ADR 0165)."""

import random
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from django.core.management import call_command
from pytest_django.fixtures import Settings

from apps.devdata.operations import seed_operations
from apps.operations import registry
from apps.operations.models import DailySample, Sample
from apps.operations.registry import Cadence, Combine, Unit
from apps.operations.services import Series, TimeRange, read_series, roll_up
from apps.operations.tests.registering import (
    make_metric,
    register,
    restored_registry,
)

pytestmark = pytest.mark.django_db

NOW = datetime(2026, 12, 27, 12, 2, 30, tzinfo=UTC)


# Early and late in a UTC day, so the windows fall differently.
TIMES = [
    NOW,
    NOW.replace(hour=0, minute=1),
    NOW.replace(hour=5, minute=0),
    NOW.replace(hour=23, minute=59),
    # A Wednesday.
    datetime(2026, 12, 23, 20, 0, tzinfo=UTC),
]


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("django.utils.timezone.now", lambda: NOW)


@pytest.fixture
def empty_registry() -> Iterator[None]:
    with restored_registry(empty=True):
        yield


def _seed(seed: int, now: datetime = NOW) -> None:
    seed_operations(now, random.Random(seed))  # noqa: S311 - made-up data, not a secret


def _values() -> tuple[list[Any], list[Any]]:
    return (
        list(
            Sample.objects.order_by("metric", "label", "at").values_list(
                "metric", "label", "at", "value"
            )
        ),
        list(
            DailySample.objects.order_by("metric", "label", "day").values_list(
                "metric", "label", "day", "minimum", "average", "maximum", "last"
            )
        ),
    )


def _all_series() -> list[tuple[TimeRange, Series]]:
    names = [metric.name for metric in registry.metrics()]
    return [
        (time_range, series)
        for time_range in TimeRange
        for each in read_series(names, time_range).values()
        for series in each
    ]


# The ranges long enough for a gap and a spike of each cadence. A daily or
# weekly metric has few points in a shorter range.
SHOWN = {
    Cadence.FIVE_MINUTES: tuple(TimeRange),
    Cadence.HOUR: tuple(TimeRange),
    Cadence.DAY: (TimeRange.YEAR,),
    Cadence.WEEK: (TimeRange.YEAR,),
}


# The whole registry once. The other times try each kind of metric.
@pytest.mark.parametrize(
    "now",
    [pytest.param(NOW, marks=pytest.mark.operations_history), *TIMES[1:]],
    ids=str,
)
def test_every_registered_series_has_data_gaps_and_spikes_in_every_range(
    now: datetime, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("django.utils.timezone.now", lambda: now)
    with restored_registry():
        # The first metrics are all sampled every 5 minutes.
        register(make_metric("seed_hourly", cadence=Cadence.HOUR, typical=50))
        register(make_metric("seed_daily", cadence=Cadence.DAY, typical=50))
        register(make_metric("seed_weekly", cadence=Cadence.WEEK, typical=50))
        _seed(1, now)
        found = _all_series()
        assert len(found) == 4 * sum(len(m.labels) for m in registry.metrics())

    shown = {(time_range, s.metric.name) for time_range, s in found if s.has_data}
    assert len(shown) == 4 * len({series.metric.name for _, series in found})
    for time_range, series in found:
        metric = series.metric
        case = (time_range, metric.name, series.label)
        # A rare thing, such as a failure, happens to some labels only.
        assert series.has_data or metric.typical < 1, case
        # A ranking has gaps by nature and stores no zeros.
        if metric.ranking or time_range not in SHOWN[metric.cadence]:
            continue
        values = [p.value for p in series.points if p.value is not None]
        assert len(values) > len(series.points) * 0.8, case
        assert len(values) < len(series.points), case
        assert min(values) >= 0, case
        # The spike stands out from the wave and the noise.
        spike = 3 * metric.typical
        if metric.unit is Unit.PERCENT:
            spike = min(spike, 100)
        assert max(values) >= spike, case


@pytest.mark.parametrize("now", TIMES, ids=str)
def test_the_year_shows_an_incomplete_day(
    now: datetime, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("django.utils.timezone.now", lambda: now)
    _seed(1, now)
    [series] = read_series(["emails_waiting"], TimeRange.YEAR)["emails_waiting"]
    assert any(point.incomplete for point in series.points)


@pytest.mark.usefixtures("clock")
def test_single_samples_are_missing_outside_the_long_gaps() -> None:
    _seed(1)
    [series] = read_series(
        ["emails_waiting"], TimeRange.DAY, end=NOW - timedelta(days=5)
    )["emails_waiting"]
    holes = [index for index, p in enumerate(series.points) if p.value is None]
    # About 1 in 200, so a day of 288 rarely has none and never many.
    assert len(holes) < 12
    stored = Sample.objects.filter(metric="emails_waiting").count()
    assert 0.94 < stored / (30.5 * 288) < 0.985


@pytest.mark.usefixtures("clock", "empty_registry")
def test_a_metric_registered_only_here_is_seeded_too() -> None:
    register(
        make_metric("hourly", cadence=Cadence.HOUR, unit=Unit.PERCENT, typical=60),
        make_metric("hourly_ranking", cadence=Cadence.HOUR, ranking=True, typical=0.4),
    )
    register(make_metric("five", combine=Combine.TOTAL, labels=("a", "b")))
    register(make_metric("daily", cadence=Cadence.DAY, combine=Combine.TOTAL))
    register(make_metric("weekly", cadence=Cadence.WEEK, unit=Unit.BYTES, typical=1e9))

    _seed(1)

    for time_range, series in _all_series():
        case = (time_range, series.metric.name)
        if series.metric.name != "hourly_ranking" and len(series.points) > 4:
            assert series.has_data, case
        for point in series.points:
            if point.value is None:
                continue
            assert point.value >= 0, case
            if series.metric.unit is Unit.PERCENT:
                assert point.value <= 100, case
            elif series.metric.unit is not Unit.SECONDS:
                assert point.value == int(point.value), case
    # OD21: a ranking stores no zeros.
    assert Sample.objects.filter(metric="hourly_ranking").exists()
    assert not Sample.objects.filter(metric="hourly_ranking", value=0).exists()
    assert not Sample.objects.filter(metric__in=["daily", "weekly"]).exists()
    # Weekly rows are on Mondays.
    weekly = DailySample.objects.filter(metric="weekly").values_list("day", flat=True)
    assert {day.weekday() for day in weekly} == {0}


@pytest.mark.usefixtures("clock")
def test_the_same_seed_makes_the_same_history() -> None:
    _seed(7)
    first = _values()
    Sample.objects.all().delete()
    DailySample.objects.all().delete()
    _seed(7)
    assert _values() == first
    Sample.objects.all().delete()
    DailySample.objects.all().delete()
    _seed(8)
    assert _values() != first


@pytest.mark.usefixtures("clock")
def test_a_roll_up_right_after_the_seed_changes_nothing() -> None:
    _seed(1)
    before = _values()
    roll_up(NOW)
    assert _values() == before


@pytest.mark.parametrize(
    "arguments",
    [("--players", "4"), ("--insights", "empty")],
    ids=["default", "insights"],
)
def test_the_command_seeds_the_history_and_says_so(
    arguments: tuple[str, ...], settings: Settings, capsys: pytest.CaptureFixture[str]
) -> None:
    settings.DEBUG = True
    call_command("seed_dev_data", *arguments)

    out = capsys.readouterr().out
    assert Sample.objects.exists()
    [line] = [line for line in out.splitlines() if "operations history" in line]
    assert line == (
        "Replaced the operations history with 13 months of made-up "
        f"numbers for {len(registry.metrics())} metrics."
    )
    assert out.index(line) < out.index("Dev logins")
