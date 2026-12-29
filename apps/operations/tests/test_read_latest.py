"""The newest sample of each series, for the tiles (#806). Made-up data."""

from datetime import UTC, datetime, timedelta

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from apps.operations.models import Sample
from apps.operations.registry import UnknownSeries
from apps.operations.services import read_latest
from apps.operations.tests.registering import make_metric, register

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("empty_registry")]

SLOT = datetime(2026, 12, 27, 12, tzinfo=UTC)
FIVE = timedelta(minutes=5)


def _sample(at: datetime, value: float, metric: str = "one", label: str = "") -> None:
    Sample.objects.create(metric=metric, label=label, at=at, value=value)


def test_each_series_gives_its_newest_sample_in_one_query() -> None:
    register(make_metric("one", labels=("a", "b")))
    register(make_metric("two"))
    register(make_metric("other"))
    _sample(SLOT - FIVE, 5, label="a")
    _sample(SLOT, 0, label="a")
    _sample(SLOT - FIVE, 7, label="b")
    _sample(SLOT, 9, metric="two")
    _sample(SLOT, 1, metric="other")

    with CaptureQueriesContext(connection) as queries:
        found = read_latest(["one", "two"], SLOT - FIVE)

    assert found == {
        ("one", "a"): (SLOT, 0),
        ("one", "b"): (SLOT - FIVE, 7),
        ("two", ""): (SLOT, 9),
    }
    assert len(queries) == 1


def test_a_sample_before_the_start_is_left_out() -> None:
    register(make_metric("one"))
    _sample(SLOT - FIVE, 5)

    assert read_latest(["one"], SLOT) == {}


def test_od2_a_metric_outside_the_registry_is_refused() -> None:
    with pytest.raises(UnknownSeries):
        read_latest(["one"], SLOT)
