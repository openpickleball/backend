"""Metrics whose numbers are complete only when their step ends (#807, ADR
0165: OD21, OD22, OD24). Made-up data only."""

import logging
import random
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta

import pytest
from celery.exceptions import SoftTimeLimitExceeded
from django.db import connection
from django.test.utils import CaptureQueriesContext

from apps.devdata.operations import seed_operations
from apps.operations.models import DailySample, Sample
from apps.operations.registry import Cadence, Combine, Reading
from apps.operations.services import (
    TimeRange,
    read_days,
    read_series,
    read_totals,
    roll_up,
    take_samples,
)
from apps.operations.tests.registering import make_metric, register

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.usefixtures("empty_registry"),
]

NOW = datetime(2026, 12, 27, 12, 3, tzinfo=UTC)
NOON = datetime(2026, 12, 27, 12, tzinfo=UTC)
MINUTE = timedelta(minutes=1)
HOUR = timedelta(hours=1)
SECRET = "made-up secret detail"


@pytest.fixture(autouse=True)
def _clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("django.utils.timezone.now", lambda: NOW)


def _times() -> list[datetime]:
    return list(Sample.objects.order_by("at").values_list("at", flat=True))


def _recorded(
    cadence: Cadence = Cadence.HOUR, missing: Iterable[datetime] = ()
) -> list[datetime]:
    """Register a finished metric, and list each step that it is asked for."""
    asked: list[datetime] = []

    def read(at: datetime) -> list[Reading]:
        asked.append(at)
        return [] if at in missing else [Reading("made_up", at.hour)]

    register(
        make_metric(cadence=cadence, combine=Combine.TOTAL, finished=True), read=read
    )
    return asked


# Taking


def test_od22_a_finished_step_is_stored_at_its_own_time() -> None:
    asked = _recorded()

    take_samples(NOW)

    # 06:00 began more than 6 hours ago, and its first counts are gone.
    hours = [NOON - n * HOUR for n in range(5, 0, -1)]
    assert asked == hours
    assert _times() == hours
    assert Sample.objects.get(at=NOON - HOUR).value == 11


def test_od22_the_steps_of_a_long_task_are_stored_after_it() -> None:
    asked = _recorded(Cadence.FIVE_MINUTES)
    take_samples(NOW)
    asked.clear()

    # Nothing sampled for 35 minutes.
    take_samples(NOW + 35 * MINUTE)

    assert asked == [NOON + n * MINUTE for n in range(0, 35, 5)]


def test_a_step_is_read_once_and_a_gap_is_asked_for_again() -> None:
    gap = NOON - 3 * HOUR
    asked = _recorded(missing=[gap])
    take_samples(NOW)
    asked.clear()

    take_samples(NOW + 5 * MINUTE)

    assert asked == [gap]
    assert gap not in _times()


def test_od17_an_error_keeps_what_was_stored_and_stops_only_this_collector(
    caplog: pytest.LogCaptureFixture,
) -> None:
    asked: list[datetime] = []

    def read(at: datetime) -> list[Reading]:
        asked.append(at)
        if len(asked) == 3:
            raise RuntimeError(SECRET)
        return [Reading("made_up", 1)]

    register(make_metric(cadence=Cadence.HOUR, finished=True), read=read)
    register(make_metric("another"))
    with caplog.at_level(logging.WARNING):
        take_samples(NOW)

    assert len(asked) == 3
    assert Sample.objects.filter(metric="made_up").count() == 2
    assert Sample.objects.filter(metric="another").count() == 1
    assert "Operations collector for made_up failed: RuntimeError" in caplog.text
    assert SECRET not in caplog.text


def test_the_soft_time_limit_passes_through() -> None:
    def read(at: datetime) -> list[Reading]:
        raise SoftTimeLimitExceeded

    register(make_metric(cadence=Cadence.HOUR, finished=True), read=read)

    with pytest.raises(SoftTimeLimitExceeded):
        take_samples(NOW)


def test_which_steps_are_missing_costs_one_query() -> None:
    _recorded()
    for name in ("b", "c"):
        register(make_metric(name, cadence=Cadence.HOUR, finished=True))
    take_samples(NOW)

    with CaptureQueriesContext(
        connection,
    ) as queries:
        take_samples(NOW + 5 * MINUTE)

    assert len(queries) == 1


# Registering


def test_one_collector_reads_finished_metrics_or_none() -> None:
    with pytest.raises(ValueError, match="finished"):
        register(make_metric("a", finished=True), make_metric("b"))


@pytest.mark.parametrize("cadence", [Cadence.DAY, Cadence.WEEK])
def test_a_finished_metric_is_hourly_at_most(cadence: Cadence) -> None:
    with pytest.raises(ValueError, match="finished"):
        register(make_metric(cadence=cadence, finished=True))


# Reading


def _read(
    monkeypatch: pytest.MonkeyPatch, now: datetime, time_range: TimeRange
) -> list[tuple[datetime, float | None, bool]]:
    monkeypatch.setattr("django.utils.timezone.now", lambda: now)
    [series] = read_series(["made_up"], time_range)["made_up"]
    return [(p.at, p.value, p.incomplete) for p in series.points]


@pytest.mark.parametrize(
    ("minutes", "newest"),
    [
        # 11:00 to 12:00 ended just now, and is stored soon.
        (2, NOON - 2 * HOUR),
        (9, NOON - 2 * HOUR),
        # It should be there by now, so it is a gap.
        (10, NOON - HOUR),
    ],
)
def test_od21_a_step_that_ended_just_now_is_not_a_gap_yet(
    monkeypatch: pytest.MonkeyPatch, minutes: int, newest: datetime
) -> None:
    _recorded()

    points = _read(monkeypatch, NOON + minutes * MINUTE, TimeRange.DAY)

    assert points[-1][0] == newest


def test_a_step_that_is_stored_shows_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    _recorded()
    take_samples(NOW)

    points = _read(monkeypatch, NOW, TimeRange.DAY)

    assert points[-1] == (NOON - HOUR, 11, False)


def test_od24_the_step_that_ended_last_is_not_expected_yet(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """4 hours in one step: 12:00 to 16:00 holds one hour at 14:02."""
    _recorded()
    Sample.objects.create(metric="made_up", at=NOON, value=1)

    points = _read(monkeypatch, NOON + 2 * HOUR + 2 * MINUTE, TimeRange.MONTH)

    assert points[-1] == (NOON, 1, False)


def test_a_whole_day_is_not_incomplete(monkeypatch: pytest.MonkeyPatch) -> None:
    _recorded()
    day = NOON.replace(hour=0) - timedelta(days=1)
    for hour in range(24):
        Sample.objects.create(metric="made_up", at=day + hour * HOUR, value=1)
    roll_up(NOW)

    points = _read(monkeypatch, NOW, TimeRange.YEAR)

    assert points[-1] == (day, 24, False)


# Sums


def _store(metric: str, label: str, at: datetime, value: float) -> None:
    Sample.objects.create(metric=metric, label=label, at=at, value=value)


def _daily(metric: str, label: str, days_ago: int, total: float) -> None:
    DailySample.objects.create(
        metric=metric,
        label=label,
        day=(NOW - timedelta(days=days_ago)).date(),
        minimum=0,
        average=0,
        maximum=0,
        last=0,
        total=total,
        samples=24,
    )


@pytest.fixture
def _two_rankings(empty_registry: None) -> None:
    for name in ("runs", "failures"):
        register(
            make_metric(
                name,
                cadence=Cadence.HOUR,
                combine=Combine.TOTAL,
                labels=("a", "b"),
                ranking=True,
                finished=True,
            )
        )


@pytest.mark.usefixtures("_two_rankings")
def test_the_total_of_each_series_over_a_range() -> None:
    _store("runs", "a", NOON - HOUR, 3)
    _store("runs", "a", NOON - 20 * HOUR, 4)
    _store("runs", "a", NOON - 30 * HOUR, 100)
    _store("failures", "b", NOON - HOUR, 1)

    assert read_totals(["runs", "failures"], TimeRange.DAY) == {
        ("runs", "a"): 7,
        ("failures", "b"): 1,
    }
    assert read_totals(["runs"], TimeRange.WEEK) == {("runs", "a"): 107}


@pytest.mark.usefixtures("_two_rankings")
def test_the_total_of_13_months_comes_from_the_daily_rows() -> None:
    _daily("runs", "a", 2, 50)
    _daily("runs", "a", 300, 5)

    assert read_totals(["runs"], TimeRange.YEAR) == {("runs", "a"): 55}


@pytest.mark.usefixtures("_two_rankings")
def test_the_total_of_each_day_and_label() -> None:
    today = NOW.date()
    _store("failures", "a", NOON - HOUR, 2)
    _store("failures", "a", NOON - 2 * HOUR, 1)
    _store("failures", "b", NOON - 24 * HOUR, 5)
    _store("failures", "b", NOON - 24 * 7 * HOUR, 9)

    assert read_days("failures", 7) == {
        ("a", today): 3,
        ("b", today - timedelta(days=1)): 5,
    }


# The development seed


def test_the_seed_leaves_out_the_step_that_goes_on() -> None:
    register(make_metric(cadence=Cadence.HOUR, finished=True))

    seed_operations(NOW, random.Random(3))  # noqa: S311 - made-up data

    assert max(_times()) < NOON
