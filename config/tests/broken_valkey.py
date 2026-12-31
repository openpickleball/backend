"""A Valkey that refuses connections, and one that never answers (#811).

Both are real sockets on this machine, and the counters get their real
connection and their real limits back. So a test sees how often a send task
really waits.

It counts the waits and does not time the task, because a busy machine can stop
a task for longer than a wait. ``test_counters.py`` proves how long one write may
wait (``test_od18_a_write_waits_at_most_a_quarter_second_and_then_not_at_all``).
"""

import socket
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any, Literal

import pytest

from config import counters

# The first import, before the autouse fixtures replace them.
_CONNECT = counters._connect
_WAIT_SECONDS = counters.WAIT_SECONDS
_SLOW_SECONDS = counters.SLOW_SECONDS

type Fault = Literal["refuses", "hangs"]
FAULTS: tuple[Fault, ...] = ("refuses", "hangs")


@contextmanager
def broken_valkey(
    fault: Fault, settings: Any, monkeypatch: pytest.MonkeyPatch
) -> Iterator[list[str]]:
    """Gives the error of each write that gave up. Only such a write waited: one
    that comes during the pause returns at once, and none can work here."""
    gave_up: list[str] = []
    give_up = counters._Writer.give_up

    def record(writer: counters._Writer, error: str) -> None:
        gave_up.append(error)
        give_up(writer, error)

    # Nothing accepts, so a client connects and then waits.
    with socket.create_server(("127.0.0.1", 0)) as server:
        settings.REDIS_URL = f"redis://127.0.0.1:{server.getsockname()[1]}/0"
        if fault == "refuses":
            server.close()
        with monkeypatch.context() as patch:
            patch.setattr(counters, "_connect", _CONNECT)
            patch.setattr(counters, "WAIT_SECONDS", _WAIT_SECONDS)
            patch.setattr(counters, "SLOW_SECONDS", _SLOW_SECONDS)
            patch.setattr(counters._Writer, "give_up", record)
            counters.forget()
            yield gave_up
            counters.forget()
