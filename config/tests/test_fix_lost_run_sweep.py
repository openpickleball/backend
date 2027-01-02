"""The clean-up of the task counters loses no run, and takes none of a worker
that lives (#807, ADR 0165, OD23). Made-up data only."""

import time
from typing import Any

import pytest

from config import counters, task_counters
from config.tests.counted_tasks import NAME
from config.tests.counter_store import CounterStore
from config.tests.test_fix_unfinished_task_runs import (  # noqa: F401 - fixtures
    MINUTE,
    Clock,
    Worker,
    _unfinished,
    clock,
    worker,
)


def _entry(store: CounterStore, token: str, started: float) -> None:
    store.hashes.setdefault(task_counters.RUNNING, {})[f"{token}:0"] = (
        f"{NAME}|{int(started * 1000)}"
    )


def _sign_of_life(store: CounterStore, token: str, at: float) -> None:
    store.hashes.setdefault(task_counters.WORKERS, {})[token] = str(int(at))


def test_a_slow_clean_up_still_counts_what_it_removed(
    counter_store: CounterStore,
    clock: Clock,  # noqa: F811
    worker: Worker,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run = counter_store.run

    def slow(command: tuple[Any, ...]) -> Any:
        if command[:2] == ("HDEL", task_counters.RUNNING):
            time.sleep(0.6)
        return run(command)

    monkeypatch.setattr(counters, "SLOW_SECONDS", 0.5)
    monkeypatch.setattr(counter_store, "run", slow)
    _entry(counter_store, "gone", clock.now - 60)
    _sign_of_life(counter_store, "gone", clock.now - 30)

    worker.beats(12 * MINUTE)

    assert task_counters.RUNNING not in counter_store.hashes
    assert _unfinished(counter_store) == 1


def test_a_clean_up_that_could_not_read_is_tried_again_soon(
    counter_store: CounterStore,
    clock: Clock,  # noqa: F811
    worker: Worker,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Not only in the next 5 minutes, or a slow time would never have one."""
    worker.beats(10 * MINUTE)
    # To just before a new window.
    window = counters.window_start(clock.now) + counters.WINDOW_SECONDS
    worker.beats(window - clock.now)
    _entry(counter_store, "gone", clock.now - 10 * MINUTE)
    _sign_of_life(counter_store, "gone", clock.now - 9 * MINUTE)
    failed: list[str] = []
    run = counter_store.run

    def fail_once(command: tuple[Any, ...]) -> Any:
        if command[0] == "HGETALL" and not failed:
            failed.append(command[1])
            raise ConnectionError("made up")
        return run(command)

    monkeypatch.setattr(counter_store, "run", fail_once)

    worker.beats(counters.WINDOW_SECONDS - 10)

    assert failed
    assert _unfinished(counter_store) == 1


def test_after_an_outage_a_worker_waits_for_the_others(
    counter_store: CounterStore,
    clock: Clock,  # noqa: F811
    worker: Worker,  # noqa: F811
) -> None:
    """Both lived on, but neither could say so."""
    worker.beats(5 * MINUTE)
    _entry(counter_store, "other", clock.now - 10)
    _sign_of_life(counter_store, "other", clock.now)
    counter_store.error = ConnectionError("made up")
    worker.beats(4 * MINUTE)
    counter_store.error = None

    # The other worker may still be in its pause.
    worker.beats(MINUTE)
    assert counter_store.hashes[task_counters.RUNNING]
    for _ in range(10):
        _sign_of_life(counter_store, "other", clock.now)
        worker.beats(MINUTE)

    assert counter_store.hashes[task_counters.RUNNING]
    assert _unfinished(counter_store) == 0
