"""A Valkey that refuses connections, and one that never answers (#811).

Both are real sockets on this machine, and the counters get their real
connection and their real limits back. So a test sees what a send task really
waits.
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
# The one wait in 30 seconds, and what a busy machine may add to it.
AT_MOST = _WAIT_SECONDS + 0.35


@contextmanager
def broken_valkey(
    fault: Fault, settings: Any, monkeypatch: pytest.MonkeyPatch
) -> Iterator[None]:
    # Nothing accepts, so a client connects and then waits.
    with socket.create_server(("127.0.0.1", 0)) as server:
        settings.REDIS_URL = f"redis://127.0.0.1:{server.getsockname()[1]}/0"
        if fault == "refuses":
            server.close()
        with monkeypatch.context() as patch:
            patch.setattr(counters, "_connect", _CONNECT)
            patch.setattr(counters, "WAIT_SECONDS", _WAIT_SECONDS)
            patch.setattr(counters, "SLOW_SECONDS", _SLOW_SECONDS)
            counters.forget()
            yield
            counters.forget()
