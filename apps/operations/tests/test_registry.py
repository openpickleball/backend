"""The registry of operations metrics (#804, ADR 0165: OD2, OD14, OD26)."""

from dataclasses import MISSING, fields
from datetime import UTC, datetime, timedelta, timezone
from typing import Any

import pytest
from django.conf import settings
from django.contrib.auth.models import Permission

from apps.operations import registry
from apps.operations.registry import (
    ALL_STAFF,
    SUPERUSERS,
    Cadence,
    Metric,
    Unit,
    UnknownSeries,
)
from apps.operations.tests.registering import make_metric, register

# OD14: raising one needs a new size estimate in the pull request.
FIVE_MINUTE_LIMIT = 200
HOURLY_LIMIT = 1000
DAILY_ROW_LIMIT = 1400


def _series(*cadences: Cadence) -> int:
    return sum(len(m.labels) for m in registry.metrics() if m.cadence in cadences)


def test_od14_the_registry_stays_under_the_series_limits() -> None:
    assert 0 < _series(Cadence.FIVE_MINUTES) <= FIVE_MINUTE_LIMIT
    assert _series(Cadence.HOUR) <= HOURLY_LIMIT
    assert _series(*Cadence) <= DAILY_ROW_LIMIT


def test_the_first_metrics_are_registered() -> None:
    found = {metric.name: metric for metric in registry.metrics()}

    assert found["queue_length"].labels == tuple(
        queue.name for queue in settings.CELERY_TASK_QUEUES
    )
    assert found["queue_length"].unit is Unit.COUNT
    assert found["emails_waiting"].unit is Unit.COUNT
    assert found["oldest_email_age"].unit is Unit.SECONDS
    assert found["worker_heartbeat_age"].unit is Unit.SECONDS


@pytest.mark.django_db
def test_od26_every_permission_named_exists() -> None:
    existing = {
        f"{app}.{codename}"
        for app, codename in Permission.objects.values_list(
            "content_type__app_label", "codename"
        )
    }
    named = {metric.seen_by for metric in registry.metrics()}

    assert named - {ALL_STAFF, SUPERUSERS} <= existing


def test_od26_who_may_see_a_metric_has_no_default() -> None:
    [seen_by] = [field for field in fields(Metric) if field.name == "seen_by"]
    assert seen_by.default is MISSING
    assert seen_by.default_factory is MISSING


@pytest.mark.usefixtures("empty_registry")
def test_a_registered_metric_is_found_with_its_collector() -> None:
    first, second = make_metric("first"), make_metric("second", labels=("a", "b"))
    register(first, second, database=False)

    assert registry.metrics() == (first, second)
    [collector] = registry.collectors()
    assert collector.metrics == (first, second)
    assert collector.database is False
    assert registry.get_metric("second") is second
    assert registry.check_series("second", "b") is second


@pytest.mark.usefixtures("empty_registry")
def test_the_decorator_returns_the_function_unchanged() -> None:
    def read(now: datetime) -> list[registry.Reading]:
        return []

    assert registry.collector(make_metric())(read) is read


@pytest.mark.usefixtures("empty_registry")
@pytest.mark.parametrize(
    ("name", "label"),
    [
        ("player@example.com", ""),
        ("made_up", "player@example.com"),
        ("made_up", "a"),
    ],
)
def test_od2_an_unknown_series_is_refused_without_its_text(
    name: str, label: str
) -> None:
    register(make_metric())

    with pytest.raises(UnknownSeries) as caught:
        registry.check_series(name, label)
    assert str(caught.value) == "This metric or label is not in the registry."


@pytest.mark.usefixtures("empty_registry")
def test_an_unknown_metric_is_refused() -> None:
    with pytest.raises(UnknownSeries):
        registry.get_metric("made_up")


@pytest.mark.usefixtures("empty_registry")
@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"name": "Upper"}, "Bad metric name"),
        ({"name": "1st"}, "Bad metric name"),
        ({"name": "with space"}, "Bad metric name"),
        ({"name": "trailing\n"}, "Bad metric name"),
        ({"name": ""}, "Bad metric name"),
        ({"name": "a" * 64}, "Bad metric name"),
        ({"labels": ()}, "has no label"),
        ({"labels": ("a", "a")}, "lists a label twice"),
        ({"labels": ("player@example.com",)}, "has a bad label"),
        ({"labels": ("with space",)}, "has a bad label"),
        ({"labels": ("trailing\n",)}, "has a bad label"),
        ({"labels": ("a" * 101,)}, "has a bad label"),
        ({"seen_by": ""}, "must say who may see it"),
        ({"seen_by": "everyone"}, "must say who may see it"),
        ({"seen_by": "matches.view match"}, "must say who may see it"),
        ({"seen_by": "matches.view_match.more"}, "must say who may see it"),
    ],
)
def test_a_bad_metric_cannot_be_registered(
    changes: dict[str, Any], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        register(make_metric(**changes))
    assert registry.metrics() == ()


@pytest.mark.usefixtures("empty_registry")
def test_the_longest_names_and_a_permission_can_be_registered() -> None:
    register(
        make_metric("a" * 63, labels=("b" * 100,), seen_by="matches.view_match"),
        make_metric("superusers_only", seen_by=SUPERUSERS),
    )
    assert len(registry.metrics()) == 2


@pytest.mark.usefixtures("empty_registry")
def test_a_collector_needs_a_metric() -> None:
    with pytest.raises(ValueError, match="at least one metric"):
        register()


@pytest.mark.usefixtures("empty_registry")
def test_a_collector_has_one_cadence() -> None:
    with pytest.raises(ValueError, match="one cadence"):
        register(make_metric("first"), make_metric("second", cadence=Cadence.HOUR))


@pytest.mark.usefixtures("empty_registry")
def test_a_name_is_registered_once() -> None:
    register(make_metric())
    with pytest.raises(ValueError, match="registered twice"):
        register(make_metric())
    with pytest.raises(ValueError, match="registered twice"):
        register(make_metric("twice"), make_metric("twice"))
    assert len(registry.metrics()) == 1


@pytest.mark.parametrize(
    ("cadence", "expected"),
    [
        (Cadence.FIVE_MINUTES, datetime(2026, 12, 27, 23, 55, tzinfo=UTC)),
        (Cadence.HOUR, datetime(2026, 12, 27, 23, tzinfo=UTC)),
        (Cadence.DAY, datetime(2026, 12, 27, tzinfo=UTC)),
        # December 27, 2026 is a Sunday, so its week began on the 21st.
        (Cadence.WEEK, datetime(2026, 12, 21, tzinfo=UTC)),
    ],
)
def test_od16_times_are_rounded_down(cadence: Cadence, expected: datetime) -> None:
    at = datetime(2026, 12, 27, 23, 59, 59, 999999, tzinfo=UTC)

    assert registry.floor(at, cadence.value) == expected
    # A time on the boundary stays.
    assert registry.floor(expected, cadence.value) == expected


def test_od16_a_week_begins_on_monday_at_midnight_utc() -> None:
    monday = datetime(2026, 12, 28, tzinfo=UTC)
    assert registry.floor(monday, Cadence.WEEK.value) == monday
    before = monday - timedelta(microseconds=1)
    assert registry.floor(before, Cadence.WEEK.value) == monday - timedelta(days=7)


def test_od16_another_time_zone_rounds_in_utc() -> None:
    local = datetime(2026, 12, 27, 20, 30, tzinfo=timezone(timedelta(hours=-5)))
    assert registry.floor(local, Cadence.DAY.value) == datetime(
        2026, 12, 28, tzinfo=UTC
    )


def test_only_days_and_weeks_go_straight_into_daily_rows() -> None:
    assert [c for c in Cadence if c.daily] == [Cadence.DAY, Cadence.WEEK]
