"""Turning finished days into daily rows, and deleting old ones (#804,
ADR 0165: OD13, OD24). Made-up data only."""

from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from apps.operations import registry, services
from apps.operations.models import DailySample, ReleaseKind, ReleaseMarker, Sample
from apps.operations.registry import Cadence, Combine
from apps.operations.services import roll_up
from apps.operations.tests.registering import make_metric, register

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("empty_registry")]

NOW = datetime(2026, 12, 27, 0, 27, tzinfo=UTC)
TODAY = date(2026, 12, 27)
MIDNIGHT = datetime(2026, 12, 27, tzinfo=UTC)


def _ago(days: int) -> date:
    return TODAY - timedelta(days=days)


def _sample(at: datetime, value: float = 1, metric: str = "made_up") -> None:
    Sample.objects.create(metric=metric, at=at, value=value)


def _daily(day: date, metric: str = "made_up", samples: int = 288) -> None:
    DailySample.objects.create(
        metric=metric,
        day=day,
        minimum=1,
        average=1,
        maximum=1,
        last=1,
        samples=samples,
    )


def _days() -> list[date]:
    return list(DailySample.objects.order_by("day").values_list("day", flat=True))


def _rows() -> list[dict[str, Any]]:
    rows = DailySample.objects.order_by("metric", "label", "day").values()
    return [dict(row) for row in rows]


def test_od13_a_finished_day_becomes_one_row_a_series() -> None:
    register(
        make_metric(labels=("a", "b")),
        make_metric("added_up", combine=Combine.TOTAL),
    )
    noon = MIDNIGHT - timedelta(hours=12)
    # Stored out of order, so "last" follows the time and not the row id.
    for minutes, value in ((10, 3), (0, 8), (5, 1)):
        at = noon + timedelta(minutes=minutes)
        Sample.objects.create(metric="made_up", label="a", at=at, value=value)
        Sample.objects.create(metric="added_up", at=at, value=value)
    Sample.objects.create(metric="made_up", label="b", at=noon, value=0)

    roll_up(NOW)

    rows = DailySample.objects.order_by("metric", "label").values_list(
        "metric",
        "label",
        "day",
        "minimum",
        "average",
        "maximum",
        "last",
        "total",
        "samples",
    )
    assert list(rows) == [
        ("added_up", "", _ago(1), 1, 4, 8, 3, 12, 3),
        ("made_up", "a", _ago(1), 1, 4, 8, 3, None, 3),
        ("made_up", "b", _ago(1), 0, 0, 0, 0, None, 1),
    ]
    # The samples stay for their 30 days.
    assert Sample.objects.count() == 7


def test_od13_a_day_runs_from_midnight_to_midnight_utc() -> None:
    register(make_metric())
    _sample(MIDNIGHT - timedelta(days=1), 1)
    _sample(MIDNIGHT - timedelta(minutes=5), 2)
    # Today is not finished.
    _sample(MIDNIGHT, 3)

    roll_up(NOW)

    row = DailySample.objects.get()
    assert (row.day, row.minimum, row.maximum, row.samples) == (_ago(1), 1, 2, 2)


def test_a_second_roll_up_the_same_day_changes_nothing() -> None:
    register(make_metric())
    for days in (1, 2, 3):
        _sample(MIDNIGHT - timedelta(days=days), days)
    roll_up(NOW)
    before = _rows()
    assert len(before) == 3

    roll_up(NOW + timedelta(hours=5))
    assert _rows() == before


def test_a_late_sample_of_the_last_day_still_counts() -> None:
    register(make_metric())
    _sample(MIDNIGHT - timedelta(minutes=10), 1)
    roll_up(NOW)
    _sample(MIDNIGHT - timedelta(minutes=5), 9)
    roll_up(NOW + timedelta(days=1))

    row = DailySample.objects.get()
    assert (row.maximum, row.last, row.samples) == (9, 9, 2)


def test_od13_missed_days_are_caught_up() -> None:
    register(make_metric())
    _daily(_ago(9))
    for days in range(1, 10):
        _sample(MIDNIGHT - timedelta(days=days))

    roll_up(NOW)

    assert _days() == [_ago(days) for days in range(9, 0, -1)]


def test_a_day_with_no_samples_stays_a_gap() -> None:
    register(make_metric())
    _sample(MIDNIGHT - timedelta(days=3))
    _sample(MIDNIGHT - timedelta(days=1))
    roll_up(NOW)
    assert _days() == [_ago(3), _ago(1)]


def test_a_daily_metrics_own_rows_do_not_hide_a_missed_day() -> None:
    register(make_metric())
    register(make_metric("weekly", cadence=Cadence.WEEK))
    register(make_metric("daily", cadence=Cadence.DAY))
    _daily(TODAY, "daily", samples=1)
    _daily(_ago(1), "weekly", samples=1)
    _sample(MIDNIGHT - timedelta(days=4))

    roll_up(NOW)

    assert DailySample.objects.get(metric="made_up").day == _ago(4)


def test_od13_the_30_day_limit_on_both_sides() -> None:
    register(make_metric())
    kept = MIDNIGHT - timedelta(days=30)
    _sample(kept)
    _sample(kept - timedelta(minutes=5))

    roll_up(NOW)

    assert [sample.at for sample in Sample.objects.all()] == [kept]
    # The deleted sample's day was rolled up first.
    assert _days() == [_ago(31), _ago(30)]


def test_od13_the_397_day_limit_on_both_sides() -> None:
    register(make_metric())
    register(make_metric("weekly", cadence=Cadence.WEEK))
    for days in (397, 398):
        _daily(_ago(days))
        _daily(_ago(days), "weekly", samples=1)

    roll_up(NOW)

    assert _days() == [_ago(397), _ago(397)]


def test_od13_a_day_that_was_not_rolled_up_is_never_deleted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    register(make_metric())
    for days in (60, 50, 40, 1):
        _sample(MIDNIGHT - timedelta(days=days))
    _daily(_ago(398))
    real = services.roll_up_day

    def fail_once(day: date) -> None:
        if day == _ago(50):
            raise RuntimeError
        real(day)

    with monkeypatch.context() as patch:
        patch.setattr(services, "roll_up_day", fail_once)
        with pytest.raises(RuntimeError):
            roll_up(NOW)
    # The day before it is done; nothing is deleted.
    assert _days() == [_ago(398), _ago(60)]
    assert Sample.objects.count() == 4

    # The next run goes on from there.
    roll_up(NOW)
    assert _days() == [_ago(60), _ago(50), _ago(40), _ago(1)]
    assert Sample.objects.count() == 1


def test_a_series_that_left_the_registry_is_still_rolled_up() -> None:
    register(make_metric(labels=("a", "removed")))
    register(make_metric("removed_metric", combine=Combine.TOTAL))
    at = MIDNIGHT - timedelta(days=31)
    Sample.objects.create(metric="made_up", label="removed", at=at, value=2)
    _sample(at, 5, "removed_metric")
    registry._collectors.clear()
    register(make_metric(labels=("a",)))

    roll_up(NOW)

    assert [(r["metric"], r["label"], r["last"]) for r in _rows()] == [
        ("made_up", "removed", 2),
        ("removed_metric", "", 5),
    ]
    assert Sample.objects.count() == 0


def test_empty_tables_are_fine() -> None:
    register(make_metric())
    roll_up(NOW)
    assert _rows() == []


def test_a_usual_run_is_a_few_queries() -> None:
    register(make_metric())
    _daily(_ago(2))
    for days in (2, 1):
        _sample(MIDNIGHT - timedelta(days=days))

    with CaptureQueriesContext(connection) as queries:
        roll_up(NOW)

    # The oldest sample, the last rolled-up day, two days, three deletes.
    assert len(queries) == 7


def test_the_time_now_is_used_when_none_is_given(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("django.utils.timezone.now", lambda: NOW)
    register(make_metric())
    _sample(MIDNIGHT - timedelta(days=1))
    roll_up()
    assert _days() == [_ago(1)]


def test_od13_the_roll_up_deletes_old_release_markers_last(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for days, value in ((398, "1.0.0"), (396, "1.1.0")):
        ReleaseMarker.objects.create(
            kind=ReleaseKind.WEB, value=value, at=NOW - timedelta(days=days)
        )
    register(make_metric())
    _sample(MIDNIGHT - timedelta(days=1))

    def fail(day: date) -> None:
        raise RuntimeError

    with monkeypatch.context() as patch:
        patch.setattr(services, "roll_up_day", fail)
        with pytest.raises(RuntimeError):
            roll_up(NOW)
    assert ReleaseMarker.objects.count() == 2

    roll_up(NOW)

    assert ReleaseMarker.objects.get().value == "1.1.0"
