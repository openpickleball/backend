"""A Valkey that answers slowly, but in time, may not delay each task
(#807, ADR 0165, OD18). The delays are real sockets on this machine.
Made-up data only."""

import socket
import time
from collections.abc import Callable

import pytest

from config import counters
from config.tests.test_counters import (  # noqa: F401 - valkey is a fixture
    _wait_for_the_helpers,
    valkey,
)

COUNT = [("HINCRBY", "made-up", "started", 1)]
DELAY = 0.15


def _answer_slowly(connection: socket.socket) -> None:
    """Every write is answered whole, after ``DELAY``."""
    while received := connection.recv(4096):
        if b"AUTH" in received:
            connection.sendall(b"+OK\r\n")
        if b"EXEC" in received:
            time.sleep(DELAY)
            connection.sendall(b"+OK\r\n+QUEUED\r\n*1\r\n:1\r\n")


@pytest.fixture
def now(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    now = [1000.0]
    monkeypatch.setattr(counters, "_clock", lambda: now[0])
    # The real limit: other tests get a longer one.
    monkeypatch.setattr(counters, "SLOW_SECONDS", 0.1, raising=False)
    return now


@pytest.mark.parametrize("helper", [True, False])
def test_od18_a_slow_write_counts_and_then_starts_the_pause(
    valkey: Callable[[Callable[[socket.socket], None]], None],  # noqa: F811
    caplog: pytest.LogCaptureFixture,
    now: list[float],
    monkeypatch: pytest.MonkeyPatch,
    helper: bool,
) -> None:
    # Only the slow limit is tested here, also on a busy computer.
    monkeypatch.setattr(counters, "WAIT_SECONDS", 5.0)
    valkey(_answer_slowly)

    assert counters.write(COUNT, helper=helper) == [1]
    began = time.monotonic()
    replies = [counters.write(COUNT, helper=helper) for _ in range(9)]
    took = time.monotonic() - began

    assert replies == [None] * 9
    assert took < DELAY
    [message] = [r.getMessage() for r in caplog.records if r.name == "config.counters"]
    assert "slow" in message
    assert "not written" not in message

    # The made-up clock moves on at once, but a thread needs time to end.
    _wait_for_the_helpers()
    now[0] += 31
    assert counters.write(COUNT, helper=helper) == [1]
