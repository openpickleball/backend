"""A seeded history leaves nothing behind for the next test (#808)."""

import random
from datetime import UTC, datetime

import pytest
from django.db import connection

from apps.devdata.operations import seed_operations
from apps.operations import registry
from apps.operations.models import DailySample, Sample
from apps.operations.tests.history import few_metrics

NOW = datetime(2026, 12, 30, 12, 2, 30, tzinfo=UTC)


def _kinds() -> set[tuple[object, ...]]:
    return {(m.cadence, m.finished, m.ranking, m.unit) for m in registry.metrics()}


def test_the_few_metrics_are_one_of_each_kind() -> None:
    before = registry.metrics()
    kinds = _kinds()

    with few_metrics():
        assert _kinds() == kinds
        assert len(registry.metrics()) == len(kinds)

    assert registry.metrics() == before


@pytest.mark.django_db
@pytest.mark.operations_history
def test_a_history_is_seeded() -> None:
    """The next test looks at what this one leaves."""
    with few_metrics():
        seed_operations(NOW, random.Random(1))  # noqa: S311 - made-up data

    assert Sample.objects.exists()
    assert DailySample.objects.exists()


@pytest.mark.django_db
def test_no_dead_rows_are_left_on_the_disk() -> None:
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT pg_relation_size('operations_sample'),"
            " pg_relation_size('operations_dailysample')"
        )
        assert cursor.fetchone() == (0, 0)
