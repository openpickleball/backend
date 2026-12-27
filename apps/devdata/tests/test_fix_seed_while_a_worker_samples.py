"""A local worker may store a sample while the seed runs (#804).

Its row can land between the seed's delete and its inserts. The seed must
not fail on it, since the players were already added by then. Made-up
data only.
"""

import random
from collections.abc import Iterator
from datetime import UTC, datetime

import pytest

from apps.devdata.operations import seed_operations
from apps.operations.models import DailySample, Sample
from apps.operations.registry import Cadence
from apps.operations.services import take_samples
from apps.operations.tests.registering import (
    make_metric,
    register,
    restored_registry,
)

pytestmark = pytest.mark.django_db

NOW = datetime(2026, 12, 27, 12, 2, 30, tzinfo=UTC)


class _WorkerRunsMeanwhile(random.Random):
    """The seed draws its number after the delete and before the inserts."""

    def uniform(self, a: float, b: float) -> float:
        assert not Sample.objects.exists()
        take_samples(NOW)
        return super().uniform(a, b)


@pytest.fixture(autouse=True)
def _empty_registry() -> Iterator[None]:
    with restored_registry(empty=True):
        yield


@pytest.mark.parametrize("cadence", [Cadence.FIVE_MINUTES, Cadence.DAY])
def test_a_row_stored_meanwhile_does_not_stop_the_seed(cadence: Cadence) -> None:
    register(make_metric(cadence=cadence))

    seed_operations(NOW, _WorkerRunsMeanwhile(1))

    assert DailySample.objects.count() > 350
    if cadence is Cadence.FIVE_MINUTES:
        assert Sample.objects.count() > 8000
