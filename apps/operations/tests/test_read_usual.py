"""The usual range of an hour of the day (#816, ADR 0165). Made-up data
only."""

from datetime import UTC, datetime, timedelta

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from apps.operations.models import Sample
from apps.operations.registry import Cadence, Combine
from apps.operations.services import read_samples, read_usual
from apps.operations.tests.registering import make_metric, register

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("empty_registry")]

NOW = datetime(2026, 3, 9, 12, 2, 30, tzinfo=UTC)
NOON = datetime(2026, 3, 9, 12, tzinfo=UTC)
HOUR = timedelta(hours=1)
# The newest hour before those that the Security tab judges.
EIGHT = NOON - 4 * HOUR
DAY = timedelta(days=1)


@pytest.fixture(autouse=True)
def _metrics(empty_registry: None) -> None:
    for name in ("one", "two"):
        register(
            make_metric(
                name, cadence=Cadence.HOUR, combine=Combine.TOTAL, finished=True
            )
        )


def _store(name: str, at: datetime, value: float) -> None:
    Sample.objects.create(metric=name, label="", at=at, value=value)


def _store_days(name: str, last: datetime, values: list[float]) -> None:
    """One value for each day, the newest first."""
    for day, value in enumerate(values):
        _store(name, last - day * DAY, value)


def test_the_range_leaves_out_the_lowest_and_the_highest_tenth() -> None:
    _store_days("one", EIGHT, [float(n) for n in range(1, 21)])

    assert read_usual(["one"], NOW) == {("one", 8): (2, 18)}


def test_nine_days_are_too_few() -> None:
    _store_days("one", EIGHT, [5.0] * 9)
    assert read_usual(["one"], NOW) == {}

    _store("one", EIGHT - 9 * DAY, 5)
    assert read_usual(["one"], NOW) == {("one", 8): (5, 5)}


def test_one_spike_does_not_move_the_range() -> None:
    _store_days("one", EIGHT, [900.0, *[4.0] * 9])

    assert read_usual(["one"], NOW) == {("one", 8): (4, 4)}


def test_a_quiet_hour_counts_and_a_gap_does_not() -> None:
    # Ten zeros, and as many days with nothing stored between them.
    for day in range(0, 20, 2):
        _store("one", EIGHT - day * DAY, 0)

    assert read_usual(["one"], NOW) == {("one", 8): (0, 0)}


def test_each_hour_of_the_day_and_each_metric_has_its_own() -> None:
    _store_days("one", EIGHT, [1.0] * 10)
    _store_days("one", NOON - 12 * HOUR, [2.0] * 10)
    _store_days("two", EIGHT, [3.0] * 10)

    # The hour is that of UTC, whatever the connection's time zone is.
    with connection.cursor() as cursor:
        cursor.execute("SET LOCAL TIME ZONE 'America/Denver'")
        with CaptureQueriesContext(
            connection,
        ) as queries:
            found = read_usual(["one", "two"], NOW)

    assert len(queries) == 1
    assert found == {("one", 8): (1, 1), ("one", 0): (2, 2), ("two", 8): (3, 3)}


def test_only_the_28_days_before_the_judged_hours_count() -> None:
    nine = EIGHT + HOUR
    _store_days("one", nine - 20 * DAY, [1.0] * 9)
    _store("one", nine - 29 * DAY, 1)
    # The Security tab judges this one.
    _store("one", nine, 1)
    assert read_usual(["one"], NOW) == {}

    _store("one", nine - DAY, 1)
    assert read_usual(["one"], NOW) == {("one", 9): (1, 1)}


def test_the_samples_of_some_metrics_from_a_time_on() -> None:
    _store("one", NOON - HOUR, 1)
    _store("one", NOON - 2 * HOUR, 2)
    _store("one", NOON - 3 * HOUR, 3)
    _store("two", NOON - HOUR, 4)

    assert read_samples(["one"], NOON - 2 * HOUR) == {
        ("one", NOON - HOUR): 1,
        ("one", NOON - 2 * HOUR): 2,
    }
