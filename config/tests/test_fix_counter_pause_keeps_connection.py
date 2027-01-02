"""A slow write that worked keeps its connection, and two threads of the
worker's main process cannot disturb each other (#807, ADR 0165, OD18).
Made-up data only."""

import threading
import time

import pytest

from config import counters
from config.tests.counter_store import CounterStore

COUNT = [("HINCRBY", "made-up", "started", 1)]


@pytest.mark.parametrize("helper", [True, False])
def test_od18_only_the_first_write_pays_for_a_slow_connection(
    counter_store: CounterStore, monkeypatch: pytest.MonkeyPatch, helper: bool
) -> None:
    now = [1000.0]
    opened: list[float] = []

    def connect(seconds: float) -> CounterStore:
        opened.append(seconds)
        time.sleep(0.6)
        return counter_store

    monkeypatch.setattr(counters, "_clock", lambda: now[0])
    monkeypatch.setattr(counters, "_connect", connect)
    monkeypatch.setattr(counters, "SLOW_SECONDS", 0.5)

    assert counters.write(COUNT, helper=helper) == [1]
    assert counters.write(COUNT, helper=helper) is None
    now[0] += 31
    replies = [counters.write(COUNT, helper=helper) for _ in range(5)]

    assert replies == [[2], [3], [4], [5], [6]]
    assert len(opened) == 1


def test_two_threads_of_the_main_process_write_one_after_the_other(
    counter_store: CounterStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """As a worker stops, Celery's timers run on a thread of their own, and
    one of them can report a hard time limit."""
    inside: list[int] = []
    most: list[int] = []
    run = counter_store.run

    def slow(command: tuple[object, ...]) -> object:
        inside.append(1)
        most.append(len(inside))
        time.sleep(0.05)
        inside.pop()
        return run(command)

    monkeypatch.setattr(counter_store, "run", slow)
    counters.write(COUNT, helper=False)
    threads = [
        threading.Thread(target=counters.write, args=[COUNT], kwargs={"helper": False})
        for _ in range(4)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(5)

    assert max(most) == 1
    assert counter_store.hashes["made-up"] == {"started": "5"}
