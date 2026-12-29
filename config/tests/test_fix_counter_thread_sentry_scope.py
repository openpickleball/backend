"""The thread that writes the counters belongs to no task (#807, #65). It
starts during the first task, and sentry-sdk gives a new thread the scopes
of the one that starts it. Made-up data only."""

import socket
from collections.abc import Callable

import pytest
import sentry_sdk

from config import counters
from config.tests.test_counters import valkey  # noqa: F401 - a fixture
from config.tests.test_sentry import (  # noqa: F401 - sentry_on is a fixture
    _items,
    sentry_on,
)

COUNT = [("HINCRBY", "made-up", "started", 1)]


def _answer(connection: socket.socket) -> None:
    while received := connection.recv(4096):
        if b"AUTH" in received:
            connection.sendall(b"+OK\r\n")
        if b"EXEC" in received:
            connection.sendall(b"+OK\r\n+QUEUED\r\n*1\r\n:1\r\n")


def test_a_later_task_adds_nothing_to_the_trace_of_the_first(
    sentry_on: None,  # noqa: F811
    valkey: Callable[[Callable[[socket.socket], None]], None],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(counters, "WAIT_SECONDS", 5.0)
    valkey(_answer)
    traces = []
    for number in range(3):
        sentry_sdk.traces.new_trace()
        with sentry_sdk.start_span(name=f"made-up task {number}") as span:
            traces.append(span.trace_id)
            assert counters.write(COUNT) == [1]
    sentry_sdk.flush()

    spans = [span for item in _items("span") for span in item["items"]]
    # Without this, a client that sends no span at all would pass.
    assert {f"made-up task {n}" for n in range(3)} <= {span["name"] for span in spans}
    assert len(set(traces)) == 3
    written = [span["trace_id"] for span in spans if span["name"].startswith("redis")]
    assert written.count(traces[0]) <= 1
