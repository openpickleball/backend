"""With Valkey down, the status did not tell that Postgres had a problem too
(#809). Made-up data only."""

from typing import Any

import pytest

from apps.accounts.tests.factories import UserFactory
from apps.charts.components import Status
from apps.operations.dashboard import Finding, Runbook, View
from apps.operations.services import TimeRange
from apps.operations.tabs import TABS
from config import data_stores, operations

pytestmark = pytest.mark.django_db

DOWN = "Valkey cannot be reached."


def _down() -> Any:
    raise ConnectionError("made-up host and port")


@pytest.fixture(autouse=True)
def asked(monkeypatch: pytest.MonkeyPatch, settings: Any) -> list[str]:
    """Valkey does not answer. The list gets each time it is asked again."""
    calls: list[str] = []

    def info() -> Any:
        calls.append("INFO")
        return _down()

    settings.OPERATIONS_POSTGRES_DISK_GIB = 1
    monkeypatch.setattr(operations, "_read_heartbeat", _down)
    monkeypatch.setattr(data_stores, "_read_info", info)
    return calls


def _find(monkeypatch: pytest.MonkeyPatch, disk: int, connections: int) -> Finding:
    """The status with both this full, in percent."""
    size = disk * 2**30 // 100 + 1
    sessions = data_stores.PostgresSessions(connections, 1, 0, 0, 0, 0, 100)
    monkeypatch.setattr(data_stores, "database_size", lambda: size)
    monkeypatch.setattr(data_stores, "postgres_sessions", lambda: sessions)
    return _judge()


def _judge() -> Finding:
    [tab] = [tab for tab in TABS if tab.slug == "data-stores"]
    found = tab.find(View(UserFactory.create(is_staff=True), TimeRange.DAY))
    assert found is not None
    return found


def test_the_status_names_valkey_first_and_then_each_other_problem(
    monkeypatch: pytest.MonkeyPatch, asked: list[str]
) -> None:
    disk = "The database fills 95% of the disk."
    connections = "92% of the connections to Postgres are in use."

    def problem(*texts: str) -> Finding:
        return Finding(Status.PROBLEM, " ".join(texts), Runbook.COMMON_CAUSES)

    assert _find(monkeypatch, 95, 10) == problem(DOWN, disk)
    assert _find(monkeypatch, 95, 92) == problem(DOWN, disk, connections)
    # A warning can wait.
    assert _find(monkeypatch, 85, 85) == problem(DOWN)
    assert not asked


@pytest.mark.parametrize("failed", ["database_size", "postgres_sessions"])
def test_a_read_of_postgres_that_fails_hides_neither(
    monkeypatch: pytest.MonkeyPatch, failed: str
) -> None:
    _find(monkeypatch, 95, 92)
    monkeypatch.setattr(data_stores, failed, _down)

    found = _judge()

    assert found.status is Status.PROBLEM
    assert found.reason.startswith(f"{DOWN} ")
    assert ("disk" in found.reason) == (failed != "database_size")
    assert ("connections" in found.reason) == (failed != "postgres_sessions")
