"""Finished metrics of a daily cadence (#814, ADR 0165: OD8, OD16, OD21).

A day is counted from a table that keeps its rows, once the day has ended.
Made-up data only.
"""

import logging
import random
from collections.abc import Callable, Iterable
from datetime import UTC, date, datetime, timedelta

import pytest
from celery.exceptions import SoftTimeLimitExceeded
from django.db import connection
from django.test.utils import CaptureQueriesContext

from apps.devdata.operations import seed_operations
from apps.operations.models import DailySample, Sample
from apps.operations.registry import Cadence, Combine, Reading
from apps.operations.services import (
    DAILY_SAMPLE_DAYS,
    TimeRange,
    last_shown_day,
    read_days,
    read_latest_days,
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

MIDNIGHT = datetime(2026, 12, 27, tzinfo=UTC)
TODAY = MIDNIGHT.date()
MINUTE = timedelta(minutes=1)
HOUR = timedelta(hours=1)
DAY = timedelta(days=1)
NOON = MIDNIGHT + 12 * HOUR
type Clock = Callable[[datetime], None]


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    def set_clock(now: datetime) -> None:
        monkeypatch.setattr("django.utils.timezone.now", lambda: now)

    set_clock(NOON)
    return set_clock


def _recorded(fails_on: Iterable[datetime] = ()) -> list[datetime]:
    """Register the metric, and list each day that it is asked for."""
    asked: list[datetime] = []

    def read(at: datetime) -> list[Reading]:
        asked.append(at)
        if at in fails_on:
            raise RuntimeError
        return [Reading("made_up", at.day)]

    register(
        make_metric(cadence=Cadence.DAY, combine=Combine.TOTAL, finished=True),
        read=read,
    )
    return asked


def _store(day: date, total: float, label: str = "", metric: str = "made_up") -> None:
    DailySample.objects.create(
        metric=metric,
        label=label,
        day=day,
        minimum=total,
        average=total,
        maximum=total,
        last=total,
        total=total,
        samples=1,
    )


def _days() -> list[date]:
    return list(DailySample.objects.order_by("day").values_list("day", flat=True))


# Taking


def test_the_first_run_fills_every_day_that_is_kept(clock: Clock) -> None:
    asked = _recorded()

    take_samples(NOON)

    assert len(asked) == DAILY_SAMPLE_DAYS
    assert asked == sorted(asked)
    assert asked[0] == MIDNIGHT - DAILY_SAMPLE_DAYS * DAY
    assert asked[-1] == MIDNIGHT - DAY
    assert _days() == [at.date() for at in asked]
    row = DailySample.objects.get(day=TODAY - DAY)
    assert (row.total, row.last, row.samples) == (26, 26, 1)
    assert not Sample.objects.exists()
    # The daily task keeps them all.
    roll_up(NOON)
    assert len(_days()) == DAILY_SAMPLE_DAYS


def test_a_stored_day_is_not_asked_for_again(clock: Clock) -> None:
    asked = _recorded()
    take_samples(NOON)
    asked.clear()

    with CaptureQueriesContext(connection) as queries:
        take_samples(NOON + 5 * MINUTE)

    assert asked == []
    assert len(queries) == 1


@pytest.mark.parametrize(
    ("minutes", "newest"),
    [
        (0, TODAY - 2 * DAY),
        (3, TODAY - 2 * DAY),
        (30, TODAY - 2 * DAY),
        # A long transaction may still have written into the day before.
        (59, TODAY - 2 * DAY),
        (60, TODAY - DAY),
        (63, TODAY - DAY),
        (12 * 60, TODAY - DAY),
    ],
)
def test_od8_a_day_is_counted_an_hour_after_it_ended(
    clock: Clock, minutes: int, newest: date
) -> None:
    asked = _recorded()

    take_samples(MIDNIGHT + minutes * MINUTE)

    assert asked[-1].date() == newest


def test_od17_an_error_stops_there_and_the_next_run_goes_on(
    clock: Clock, caplog: pytest.LogCaptureFixture
) -> None:
    bad = MIDNIGHT - 300 * DAY
    fails = [bad]
    asked = _recorded(fails)
    with caplog.at_level(logging.WARNING):
        take_samples(NOON)
    assert asked[-1] == bad
    assert len(_days()) == DAILY_SAMPLE_DAYS - 300
    fails.clear()
    asked.clear()

    take_samples(NOON + 5 * MINUTE)

    assert asked[0] == bad
    assert len(_days()) == DAILY_SAMPLE_DAYS


def test_the_soft_time_limit_keeps_what_is_stored(clock: Clock) -> None:
    def read(at: datetime) -> list[Reading]:
        if at == MIDNIGHT - 200 * DAY:
            raise SoftTimeLimitExceeded
        return [Reading("made_up", 1)]

    register(make_metric(cadence=Cadence.DAY, finished=True), read=read)

    with pytest.raises(SoftTimeLimitExceeded):
        take_samples(NOON)

    assert len(_days()) == DAILY_SAMPLE_DAYS - 200


def test_the_hourly_ones_still_go_back_six_hours(clock: Clock) -> None:
    asked = _recorded()
    hours: list[datetime] = []

    def read(at: datetime) -> list[Reading]:
        hours.append(at)
        return []

    register(make_metric("hourly", cadence=Cadence.HOUR, finished=True), read=read)

    take_samples(NOON)

    assert len(asked) == DAILY_SAMPLE_DAYS
    assert hours == [NOON - n * HOUR for n in range(6, 0, -1)]


def test_the_roll_up_does_not_take_these_rows_for_its_own(clock: Clock) -> None:
    """Else it would skip the days of the other metrics."""
    _recorded()
    register(make_metric("other", cadence=Cadence.HOUR))
    take_samples(NOON)
    for days in (3, 2, 1):
        Sample.objects.create(metric="other", at=NOON - days * DAY, value=7)
    before = list(DailySample.objects.filter(metric="made_up").values())

    roll_up(NOON)

    assert DailySample.objects.filter(metric="other").count() == 3
    assert list(DailySample.objects.filter(metric="made_up").values()) == before


# Reading

# (minutes after midnight, how many days ago the newest day shown is). The
# run of 01:03 stores a day, and 01:10 is the latest that it can be there.
TIMES = [(3, 2), (30, 2), (63, 2), (72, 1), (12 * 60, 1)]
LENGTHS = {
    TimeRange.DAY: 1,
    TimeRange.WEEK: 7,
    TimeRange.MONTH: 30,
    TimeRange.YEAR: DAILY_SAMPLE_DAYS,
}


@pytest.mark.parametrize("time_range", TimeRange)
@pytest.mark.parametrize(("minutes", "ago"), TIMES)
def test_every_range_ends_with_the_last_day_that_is_counted(
    clock: Clock, minutes: int, ago: int, time_range: TimeRange
) -> None:
    now = MIDNIGHT + minutes * MINUTE
    _recorded()
    # The day before, and then this one, as production does.
    take_samples(MIDNIGHT - 12 * HOUR)
    roll_up(MIDNIGHT - 12 * HOUR)
    take_samples(now)
    if minutes >= 27:
        roll_up(now)
    clock(now)

    [series] = read_series(["made_up"], time_range)["made_up"]

    newest = MIDNIGHT - ago * DAY
    assert last_shown_day(now) == newest.date()
    assert series.step == DAY
    assert series.points[-1].at == newest
    assert [point.value for point in series.points] == [
        point.at.day for point in series.points
    ]
    assert not any(point.incomplete for point in series.points)
    # The oldest day is deleted at 00:27, before the newest one is counted.
    lost = time_range is TimeRange.YEAR and ago == 2
    assert len(series.points) == LENGTHS[time_range] - lost
    assert read_totals(["made_up"], time_range) == {
        ("made_up", ""): sum(point.at.day for point in series.points)
        # At 00:03 the oldest day is still there.
        + (series.points[0].at - DAY).day * (lost and minutes < 27)
    }


def test_od21_a_day_that_is_missing_is_a_gap(clock: Clock) -> None:
    _recorded()
    _store(TODAY - 2 * DAY, 5)

    [series] = read_series(["made_up"], TimeRange.WEEK)["made_up"]

    assert [point.value for point in series.points][-3:] == [None, 5, None]


def test_the_other_metrics_of_a_page_keep_their_own_end(clock: Clock) -> None:
    _recorded()
    register(make_metric("each_day", cadence=Cadence.DAY, combine=Combine.LAST))
    _store(TODAY - DAY, 5)
    _store(TODAY, 6, metric="each_day")

    found = read_series(["made_up", "each_day"], TimeRange.DAY)

    assert [(p.at, p.value) for p in found["made_up"][0].points] == [
        (MIDNIGHT - DAY, 5)
    ]
    assert [(p.at, p.value) for p in found["each_day"][0].points] == [(MIDNIGHT, 6)]


def test_the_total_of_the_period_before(clock: Clock) -> None:
    _recorded()
    for ago in range(1, 16):
        _store(TODAY - ago * DAY, 1 if ago <= 7 else 10)

    assert read_totals(["made_up"], TimeRange.WEEK) == {("made_up", ""): 7}
    assert read_totals(["made_up"], TimeRange.WEEK, periods_back=1) == {
        ("made_up", ""): 70
    }
    assert read_totals(["made_up"], TimeRange.DAY, periods_back=1) == {
        ("made_up", ""): 1
    }


@pytest.mark.parametrize(("minutes", "ago"), TIMES)
def test_the_days_of_a_daily_metric(clock: Clock, minutes: int, ago: int) -> None:
    register(
        make_metric(
            cadence=Cadence.DAY,
            combine=Combine.TOTAL,
            finished=True,
            labels=("a", "b"),
        )
    )
    for days in range(5):
        _store(TODAY - days * DAY, days, label="a")
        _store(TODAY - days * DAY, 10 + days, label="b")
    clock(MIDNIGHT + minutes * MINUTE)

    assert read_days("made_up", 2, labels=["b"]) == {
        ("b", TODAY - (ago + 1) * DAY): 11 + ago,
        ("b", TODAY - ago * DAY): 10 + ago,
    }
    assert len(read_days("made_up", 2)) == 4


def test_the_days_of_a_daily_metric_that_goes_on_hold_today(clock: Clock) -> None:
    register(make_metric(cadence=Cadence.DAY, combine=Combine.TOTAL))
    _store(TODAY, 3)

    assert read_days("made_up", 1) == {("", TODAY): 3}


def test_the_newest_daily_row_of_each_series(clock: Clock) -> None:
    register(make_metric(cadence=Cadence.DAY, labels=("a", "b", "c")))
    _store(TODAY, 3, label="a")
    _store(TODAY - DAY, 2, label="a")
    _store(TODAY - DAY, 4, label="b")
    _store(TODAY - 2 * DAY, 5, label="c")

    with CaptureQueriesContext(connection) as queries:
        found = read_latest_days(["made_up"], TODAY - DAY)

    assert found == {
        ("made_up", "a"): (TODAY, 3),
        ("made_up", "b"): (TODAY - DAY, 4),
    }
    assert len(queries) == 1


def test_the_seed_ends_with_yesterday(clock: Clock) -> None:
    register(make_metric(cadence=Cadence.DAY, combine=Combine.TOTAL, finished=True))

    seed_operations(NOON, random.Random(3))  # noqa: S311 - made-up data

    assert max(_days()) == TODAY - DAY
