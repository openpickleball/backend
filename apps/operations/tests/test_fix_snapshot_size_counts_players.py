"""The size of the engine snapshot is stored rounded up to 100 KB (#812, ADR
0165: OD8, OD26).

One match between new players adds about a kilobyte. All staff see the size by
the hour, so the exact one would tell how many players were rated for the first
time, which needs ``players.view_player``. Made-up data only.
"""

import json
from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
from django.core.cache import cache
from django.db import connection

from apps.operations.collectors import read_unrated_matches
from apps.ratings.engine_adapter import live_config
from apps.ratings.models import EngineSnapshot

pytestmark = pytest.mark.django_db

NOW = datetime(2026, 3, 11, 12, 3, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _empty_cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


def _store_snapshot(length: int | None) -> None:
    """A made-up snapshot whose text has ``length`` bytes, or an empty one."""
    labels = live_config()
    row = EngineSnapshot.objects.create(
        parameter_fingerprint=labels.parameter_fingerprint,
        config_fingerprint=labels.config_fingerprint,
        config_version=labels.config_version,
        params_version=labels.params_version,
        engine_version="0.0.1",
        snapshot={},
    )
    if length is None:
        return
    empty = len(json.dumps({"made_up": ""}))
    text = json.dumps({"made_up": "x" * (length - empty)})
    with connection.cursor() as cursor:
        cursor.execute(
            "UPDATE ratings_enginesnapshot SET snapshot = %s WHERE id = %s",
            [text, row.pk],
        )
        cursor.execute(
            "SELECT octet_length(snapshot::text) FROM ratings_enginesnapshot"
        )
        assert cursor.fetchone() == (length,)


def _size() -> float:
    [size] = [
        reading.value
        for reading in read_unrated_matches(NOW)
        if reading.metric == "engine_snapshot_size"
    ]
    return size


@pytest.mark.parametrize(
    ("length", "stored"),
    [
        (1_000, 100_000),
        (99_999, 100_000),
        (100_000, 100_000),
        (100_001, 200_000),
        (1_250_000, 1_300_000),
    ],
)
def test_the_size_is_rounded_up_to_100_kb(length: int, stored: int) -> None:
    _store_snapshot(length)

    assert _size() == stored


def test_an_empty_snapshot_has_no_size() -> None:
    _store_snapshot(None)

    assert _size() == 0


def test_no_snapshot_has_no_size() -> None:
    assert _size() == 0
