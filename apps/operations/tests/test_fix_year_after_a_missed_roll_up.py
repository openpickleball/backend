"""A year has no false gap when a daily roll-up was missed, or when one
finishes during the read (#804, ADR 0165 OD21). Made-up data only."""

from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from django.db import connection

from apps.operations.models import Sample
from apps.operations.registry import Combine
from apps.operations.services import TimeRange, read_series, roll_up
from apps.operations.tests.registering import make_metric, register

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("empty_registry")]

NOW = datetime(2026, 12, 27, 0, 10, tzinfo=UTC)
FIVE = timedelta(minutes=5)


@pytest.fixture(autouse=True)
def _clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("django.utils.timezone.now", lambda: NOW)


def _samples(day: int, *values: float) -> None:
    start = datetime(2026, 12, day, tzinfo=UTC)
    Sample.objects.bulk_create(
        [
            Sample(metric="made_up", at=start + n * FIVE, value=value)
            for n, value in enumerate(values)
        ]
    )


def _days() -> dict[date, tuple[float | None, bool]]:
    [series] = read_series(["made_up"], TimeRange.YEAR)["made_up"]
    return {p.at.date(): (p.value, p.incomplete) for p in series.points}


@pytest.mark.parametrize(
    ("combine", "value"),
    [
        (Combine.TOTAL, 9),
        (Combine.AVERAGE, 3),
        (Combine.LAST, 2),
        (Combine.HIGHEST, 6),
    ],
)
def test_a_day_whose_roll_up_was_missed_comes_from_its_samples(
    combine: Combine, value: float
) -> None:
    register(make_metric(combine=combine))
    _samples(24, 1)
    roll_up(datetime(2026, 12, 25, 0, 27, tzinfo=UTC))
    # The run of the 26th was missed, and that of the 27th is still to come.
    _samples(25, 1, 6, 2)
    _samples(26, *[1] * 144)

    before = _days()

    assert before[date(2026, 12, 25)] == (value, True)
    day_26 = 144 if combine is Combine.TOTAL else 1
    assert before[date(2026, 12, 26)] == (day_26, False)
    # The roll-up that catches up changes nothing on the chart.
    roll_up(datetime(2026, 12, 27, 0, 27, tzinfo=UTC))
    assert _days() == before


def test_a_roll_up_that_finishes_during_the_read_leaves_no_gap() -> None:
    register(make_metric())
    _samples(25, 1)
    roll_up(datetime(2026, 12, 26, 0, 27, tzinfo=UTC))
    _samples(26, 2)
    queries = 0

    def roll_up_before_the_second_query(
        execute: Callable[..., Any], sql: str, params: Any, many: bool, context: Any
    ) -> Any:
        nonlocal queries
        queries += 1
        if queries == 2:
            roll_up(datetime(2026, 12, 27, 0, 27, tzinfo=UTC))
        return execute(sql, params, many, context)

    with connection.execute_wrapper(roll_up_before_the_second_query):
        days = _days()

    # Without a second query the roll-up would not have run in the middle.
    assert queries > 2
    assert days[date(2026, 12, 26)] == (2, True)
