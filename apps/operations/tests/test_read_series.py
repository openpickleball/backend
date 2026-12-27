"""Reading series for the charts (#804, ADR 0165: OD21, OD24, OD25, OD29).
Made-up data only."""

from datetime import UTC, date, datetime, timedelta

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from apps.operations.models import DailySample, Sample
from apps.operations.registry import Cadence, Combine, UnknownSeries
from apps.operations.services import (
    Series,
    TimeRange,
    last_sample_at,
    read_series,
    roll_up,
)
from apps.operations.tests.registering import make_metric, register

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.usefixtures("empty_registry", "clock"),
]

NOW = datetime(2026, 12, 27, 12, 2, 30, tzinfo=UTC)
SLOT = datetime(2026, 12, 27, 12, tzinfo=UTC)
FIVE = timedelta(minutes=5)
HOUR = timedelta(hours=1)
DAY = timedelta(days=1)


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("django.utils.timezone.now", lambda: NOW)


def _sample(at: datetime, value: float = 1, metric: str = "made_up") -> None:
    Sample.objects.create(metric=metric, at=at, value=value)


def _daily(day: date, value: float = 1, *, samples: int = 288) -> None:
    DailySample.objects.create(
        metric="made_up",
        day=day,
        minimum=value - 1,
        average=value,
        maximum=value + 1,
        last=value + 0.5,
        total=value * samples,
        samples=samples,
    )


def _one(time_range: TimeRange, *, end: datetime | None = None) -> Series:
    [series] = read_series(["made_up"], time_range, end=end)["made_up"]
    return series


def _values(series: Series) -> dict[datetime, float]:
    return {p.at: p.value for p in series.points if p.value is not None}


@pytest.mark.parametrize(
    ("time_range", "slug", "step", "count", "newest"),
    [
        (TimeRange.DAY, "24h", FIVE, 288, SLOT),
        (TimeRange.WEEK, "7d", HOUR, 168, SLOT),
        (TimeRange.MONTH, "30d", 4 * HOUR, 180, SLOT),
        (TimeRange.YEAR, "13m", DAY, 397, datetime(2026, 12, 27, tzinfo=UTC)),
    ],
)
def test_od29_each_range_has_its_step_and_works_when_empty(
    time_range: TimeRange, slug: str, step: timedelta, count: int, newest: datetime
) -> None:
    register(make_metric(labels=("a", "b")))

    found = read_series(["made_up"], time_range)

    assert time_range.slug == slug
    assert [series.label for series in found["made_up"]] == ["a", "b"]
    for series in found["made_up"]:
        assert series.metric.name == "made_up"
        assert series.step == step
        assert series.has_data is False
        # The newest slot is not due yet, so it is left out while empty.
        assert len(series.points) == count - 1
        assert series.points[-1].at == newest - step
        assert series.points[0].at == newest - (count - 1) * step
        assert all(p.value is None and not p.incomplete for p in series.points)


@pytest.mark.parametrize(
    ("time_range", "gap"),
    [
        (TimeRange.DAY, 3 * FIVE),
        (TimeRange.WEEK, 5 * HOUR),
        (TimeRange.MONTH, 16 * HOUR),
        (TimeRange.YEAR, 100 * DAY),
    ],
)
def test_od21_a_gap_in_the_middle_stays_a_gap(
    time_range: TimeRange, gap: timedelta
) -> None:
    register(make_metric())
    step = time_range.step
    newest = datetime(2026, 12, 27, tzinfo=UTC) if step == DAY else SLOT
    missing = newest - gap
    for at in (missing - step, missing + step):
        if step == DAY:
            _daily(at.date(), 0)
        else:
            _sample(at, 0)

    points = {p.at: p.value for p in _one(time_range).points}

    assert points[missing] is None
    # A stored zero is a number, not a gap.
    assert points[missing - step] is not None
    assert points[missing + step] is not None


def test_the_newest_slot_shows_once_it_has_a_sample() -> None:
    register(make_metric())
    _sample(SLOT, 7)

    series = _one(TimeRange.DAY)

    assert len(series.points) == 288
    assert (series.points[-1].at, series.points[-1].value) == (SLOT, 7)
    assert series.has_data is True


def test_an_earlier_empty_slot_is_a_gap_even_at_the_end() -> None:
    register(make_metric())
    # Nothing for the last hour: only the slot still filling is left out.
    _sample(SLOT - HOUR)
    series = _one(TimeRange.DAY)
    assert series.points[-1].at == SLOT - FIVE
    assert series.points[-1].value is None


def test_an_end_in_the_past_reads_an_earlier_period() -> None:
    register(make_metric())
    end = NOW - timedelta(days=2)
    _sample(SLOT)
    _sample(SLOT - timedelta(days=2, hours=1), 4)

    series = _one(TimeRange.DAY, end=end)

    # Its last slot was due long ago, so an empty one is a gap.
    assert len(series.points) == 288
    assert series.points[-1].at == SLOT - timedelta(days=2)
    assert series.points[-1].value is None
    assert _values(series) == {SLOT - timedelta(days=2, hours=1): 4}


def test_an_end_in_the_past_reads_its_last_slot_whole() -> None:
    register(make_metric())
    end = SLOT - timedelta(days=2)
    _sample(end + timedelta(minutes=55), 4)
    _sample(end + HOUR, 9)
    assert _values(_one(TimeRange.WEEK, end=end)) == {end: 4}


def test_an_end_in_the_future_ends_now() -> None:
    register(make_metric())
    series = _one(TimeRange.DAY, end=NOW + timedelta(days=9))
    assert series.points[-1].at == SLOT - FIVE


def test_both_ends_of_a_range() -> None:
    register(make_metric())
    first = SLOT - 287 * FIVE
    _sample(first, 1)
    _sample(first - FIVE, 2)
    assert _values(_one(TimeRange.DAY)) == {first: 1}


@pytest.mark.parametrize(
    ("combine", "expected", "expected_daily"),
    [
        (Combine.TOTAL, 9, 2880),
        (Combine.AVERAGE, 3, 10),
        (Combine.LAST, 1, 10.5),
        (Combine.HIGHEST, 6, 11),
    ],
)
def test_od29_samples_combine_as_their_metric_says(
    combine: Combine, expected: float, expected_daily: float
) -> None:
    register(make_metric(combine=combine))
    hour = SLOT - 2 * HOUR
    # Stored out of order, so "last" follows the time and not the row id.
    for minutes, value in ((55, 1), (0, 2), (30, 6)):
        _sample(hour + timedelta(minutes=minutes), value)
    _daily(date(2026, 12, 20), 10)

    assert _values(_one(TimeRange.WEEK)) == {hour: expected}
    assert _values(_one(TimeRange.YEAR)) == {
        datetime(2026, 12, 20, tzinfo=UTC): expected_daily
    }


@pytest.mark.parametrize(("samples", "incomplete"), [(5, True), (6, False)])
def test_od24_a_slot_with_under_half_its_samples_is_incomplete(
    samples: int, incomplete: bool
) -> None:
    register(make_metric())
    hour = SLOT - 2 * HOUR
    for n in range(samples):
        _sample(hour + n * FIVE)
    [point] = [p for p in _one(TimeRange.WEEK).points if p.at == hour]
    assert point.incomplete is incomplete


@pytest.mark.parametrize(("samples", "incomplete"), [(143, True), (144, False)])
def test_od24_a_partly_sampled_day_says_so(samples: int, incomplete: bool) -> None:
    register(make_metric())
    _daily(date(2026, 12, 20), samples=samples)
    [point] = [p for p in _one(TimeRange.YEAR).points if p.value is not None]
    assert point.incomplete is incomplete


def test_od24_a_ranking_is_never_incomplete() -> None:
    register(make_metric(ranking=True))
    _sample(SLOT - 2 * HOUR)
    _daily(date(2026, 12, 20), samples=1)
    for time_range in TimeRange:
        assert not any(p.incomplete for p in _one(time_range).points)


@pytest.mark.parametrize(
    ("cadence", "time_range", "step", "count"),
    [
        (Cadence.HOUR, TimeRange.DAY, HOUR, 24),
        (Cadence.HOUR, TimeRange.MONTH, 4 * HOUR, 180),
        (Cadence.DAY, TimeRange.DAY, DAY, 1),
        (Cadence.DAY, TimeRange.MONTH, DAY, 30),
        (Cadence.WEEK, TimeRange.DAY, 7 * DAY, 1),
        (Cadence.WEEK, TimeRange.MONTH, 7 * DAY, 4),
        (Cadence.WEEK, TimeRange.YEAR, 7 * DAY, 56),
    ],
)
def test_a_slow_metric_has_no_step_shorter_than_its_cadence(
    cadence: Cadence, time_range: TimeRange, step: timedelta, count: int
) -> None:
    register(make_metric(cadence=cadence))
    monday = date(2026, 12, 21)
    if cadence is Cadence.WEEK:
        _daily(monday, samples=1)
    elif cadence is Cadence.DAY:
        _daily(date(2026, 12, 27), samples=1)
    else:
        _sample(SLOT)

    series = _one(time_range)

    assert series.step == step
    assert len(series.points) == count
    newest = series.points[-1]
    assert newest.value is not None
    if cadence is Cadence.WEEK:
        assert newest.at.date() == monday
    if cadence.daily:
        assert newest.incomplete is False


def test_a_year_of_a_sampled_metric_ends_yesterday() -> None:
    register(make_metric())
    _sample(SLOT)
    _sample(SLOT - DAY, 5)
    roll_up(NOW)

    series = _one(TimeRange.YEAR)

    assert series.points[-1].at == datetime(2026, 12, 26, tzinfo=UTC)
    assert series.points[-1].value == 5


def test_a_daily_metric_keeps_its_gap_beside_a_sampled_one() -> None:
    register(make_metric("sampled"))
    register(make_metric("daily", cadence=Cadence.DAY))
    yesterday = datetime(2026, 12, 26, tzinfo=UTC)
    # Only a sampled metric's day is worked out from samples. A daily metric
    # stores its own row, so a stray sample of one is not read.
    _sample(yesterday, 4, "sampled")
    _sample(yesterday, 4, "daily")

    found = read_series(["sampled", "daily"], TimeRange.YEAR)

    newest = {name: series.points[-1] for name, [series] in found.items()}
    assert (newest["sampled"].at, newest["sampled"].value) == (yesterday, 4)
    assert (newest["daily"].at, newest["daily"].value) == (yesterday, None)


def test_a_past_end_reads_days_that_are_not_rolled_up_yet() -> None:
    register(make_metric())
    for day, value in ((24, 3), (25, 4), (26, 5)):
        _sample(datetime(2026, 12, day, tzinfo=UTC), value)

    series = _one(TimeRange.YEAR, end=datetime(2026, 12, 25, 12, tzinfo=UTC))

    assert _values(series) == {
        datetime(2026, 12, 24, tzinfo=UTC): 3,
        datetime(2026, 12, 25, tzinfo=UTC): 4,
    }


def test_a_year_reads_no_samples_from_before_the_last_rolled_up_day() -> None:
    """Otherwise every read would combine up to 30 days of samples."""
    register(make_metric())
    _daily(date(2026, 12, 25))
    _sample(datetime(2026, 12, 24, tzinfo=UTC), 3)

    # The row's highest value is 2.
    assert _values(_one(TimeRange.YEAR)) == {datetime(2026, 12, 25, tzinfo=UTC): 2}


def test_daily_metrics_alone_need_no_question_about_the_roll_up() -> None:
    register(make_metric(cadence=Cadence.DAY))
    with CaptureQueriesContext(connection) as queries:
        read_series(["made_up"], TimeRange.YEAR)
    assert len(queries) == 1


def test_the_same_day_and_month_do_not_mix_labels_or_metrics() -> None:
    register(make_metric(labels=("a", "b")), make_metric("other", labels=("b",)))
    Sample.objects.create(metric="made_up", label="a", at=SLOT, value=1)
    Sample.objects.create(metric="made_up", label="b", at=SLOT, value=2)
    Sample.objects.create(metric="other", label="b", at=SLOT, value=3)

    found = read_series(["other", "made_up"], TimeRange.DAY)

    assert list(found) == ["other", "made_up"]
    assert [s.points[-1].value for s in found["made_up"]] == [1, 2]
    assert [s.points[-1].value for s in found["other"]] == [3]


def test_the_number_of_queries_does_not_grow_with_the_metrics() -> None:
    labels = tuple(f"label{n}" for n in range(20))
    names = [f"metric{n}" for n in range(10)]
    register(*(make_metric(name, labels=labels) for name in names))
    register(*(make_metric(f"h_{n}", cadence=Cadence.HOUR) for n in names))
    register(*(make_metric(f"d_{n}", cadence=Cadence.DAY) for n in names))
    every = [f"{prefix}{name}" for prefix in ("", "h_", "d_") for name in names]

    # One for each step: 5 minutes, an hour, a day. A year adds one, which
    # asks whether yesterday was rolled up.
    for time_range, most in ((TimeRange.DAY, 3), (TimeRange.YEAR, 2)):
        with CaptureQueriesContext(connection) as queries:
            found = read_series(every, time_range)
        assert len(found) == 30
        assert len(queries) == most


def test_an_unknown_metric_is_refused() -> None:
    register(make_metric())
    with pytest.raises(UnknownSeries):
        read_series(["made_up", "other"], TimeRange.DAY)


def test_no_metric_is_no_series() -> None:
    assert read_series([], TimeRange.DAY) == {}


def test_od25_the_time_of_the_last_sample() -> None:
    register(make_metric())
    assert last_sample_at() is None
    _sample(SLOT)
    _sample(SLOT - DAY)
    assert last_sample_at() == SLOT
