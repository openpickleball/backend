"""Rates of Valkey were stored over two lives of the server, when the kept
reading was taken soon after a start (#809, ADR 0165, OD21). Made-up data
only."""

from datetime import UTC, datetime, timedelta

import pytest

from apps.operations import registry
from config import data_stores
from config.tests.valkey_info import VALKEY_INFO

NOW = datetime(2026, 3, 9, 11, tzinfo=UTC)
RATES = {"valkey_commands", "valkey_hit_rate", "valkey_keys_removed"}


def _stored(
    monkeypatch: pytest.MonkeyPatch, now: datetime, uptime: int, *counts: int
) -> set[str]:
    """The metrics that a run at ``now`` stores."""
    names = [
        *("total_commands_processed", "keyspace_hits", "keyspace_misses"),
        *("evicted_keys", "expired_keys"),
    ]
    answer = VALKEY_INFO | dict(zip(names, counts, strict=True))
    answer["uptime_in_seconds"] = uptime
    monkeypatch.setattr(data_stores, "_read_info", lambda: answer)
    [collector] = [
        one
        for one in registry.collectors()
        if "valkey_memory" in {metric.name for metric in one.metrics}
    ]
    return {reading.metric for reading in collector.read(now)}


@pytest.mark.parametrize(
    ("uptime", "expected"),
    [
        # It started 50 seconds after the first reading, and every number has
        # passed its old one since.
        (250, {"valkey_memory"}),
        (360, {"valkey_memory", *RATES}),
        # A first reading that came some seconds late is no restart.
        (335, {"valkey_memory", *RATES}),
    ],
)
def test_od21_a_restart_soon_after_a_start_gives_a_gap(
    monkeypatch: pytest.MonkeyPatch, uptime: int, expected: set[str]
) -> None:
    _stored(monkeypatch, NOW, 60, 1000, 500, 100, 0, 5)

    later = NOW + timedelta(minutes=5)

    assert _stored(monkeypatch, later, uptime, 5000, 2500, 500, 0, 30) == expected
