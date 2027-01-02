"""A watcher whose thread could not start was never tried again, and ended the
process's last write (#808, OD18). Made-up data only."""

import threading
from collections.abc import Iterator
from typing import Any

import pytest

from config import request_counters
from config.tests.counter_store import CounterStore

REAL_START = request_counters.start


@pytest.fixture(autouse=True)
def _no_thread_is_left(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """The first start fails, and the next ones work."""
    real = threading.Thread.start
    failed: list[str] = []

    def start(self: threading.Thread) -> None:
        if self.name == request_counters.WATCHER and not failed:
            failed.append(self.name)
            raise RuntimeError("can't start new thread")
        real(self)

    monkeypatch.setattr(threading.Thread, "start", start)
    yield
    request_counters._here().stopping.set()


def _start_fails() -> None:
    with pytest.raises(RuntimeError):
        REAL_START()


def test_the_next_request_tries_to_start_the_watcher_again() -> None:
    _start_fails()

    REAL_START()

    thread: Any = request_counters._here().thread
    assert thread is not None
    assert thread.is_alive()


def test_a_process_without_its_watcher_still_writes_what_is_left(
    counter_store: CounterStore,
) -> None:
    _start_fails()
    request_counters.note("restarts")

    request_counters.stop()

    [fields] = counter_store.hashes.values()
    assert fields == {"restarts": "1"}
