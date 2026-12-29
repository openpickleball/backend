"""Only a run that was really lost counts as "never finished" (#807, ADR
0165, OD23). A run whose end could not be written leaves its entry behind,
and that entry must never count. Made-up data only."""

import threading
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import pytest
from billiard.einfo import ExceptionInfo
from celery import signals
from celery.exceptions import TimeLimitExceeded, WorkerLostError
from celery.worker import state as worker_state
from celery.worker.request import Request

from config import celery_app, counters, task_counters
from config.tests.counted_tasks import NAME, made_up_counted_task, run
from config.tests.counter_store import CounterStore

NOW = 1_772_971_350.0
MINUTE = 60


class Clock:
    def __init__(self) -> None:
        self.now = NOW

    def move(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture(autouse=True)
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    clock = Clock()
    for module, name in (
        (task_counters, "_time"),
        (task_counters, "_clock"),
        (counters, "_clock"),
    ):
        monkeypatch.setattr(module, name, lambda: clock.now)
    monkeypatch.setattr(
        task_counters, "LABELS", (*task_counters.TASK_NAMES, NAME, task_counters.OTHER)
    )
    monkeypatch.setattr(worker_state, "active_requests", set())
    return clock


class Worker:
    """One worker, whose main process and child take turns in this process."""

    def __init__(self, clock: Clock) -> None:
        self.clock = clock
        task_counters.forget()
        task_counters.main_started()
        task_counters.main_ready(1)
        self.main = task_counters._main
        self.be_main()
        signals.heartbeat_sent.send(sender=None)

    def be_main(self) -> None:
        task_counters._child, task_counters._main = None, self.main

    def new_child(self) -> None:
        """The first child, or one in the place of a child that is gone."""
        self.be_main()
        task_counters.child_started(0)

    def beats(self, seconds: float) -> None:
        self.be_main()
        for _ in range(int(seconds // 2)):
            signals.heartbeat_sent.send(sender=None)
            self.clock.move(2)


@pytest.fixture
def worker(clock: Clock) -> Any:
    worker = Worker(clock)
    worker.new_child()
    yield worker
    task_counters.forget()


def _unfinished(store: CounterStore) -> int:
    return sum(
        int(window.get(f"unfinished:{NAME}", 0))
        for key, window in store.hashes.items()
        if key.startswith("open-counters:worker:")
    )


def _run_without_its_end(
    store: CounterStore, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A run that succeeds while Valkey fails. The pause goes on after it."""
    with monkeypatch.context() as patch:
        patch.setattr(
            made_up_counted_task,
            "run",
            lambda outcome: setattr(store, "error", ConnectionError("made up")),
        )
        run()
    store.error = None
    for thread in threading.enumerate():
        if thread.name == counters.HELPER:
            thread.join(5)
    assert store.hashes[task_counters.RUNNING]


def _dies() -> None:
    """A run whose process ends without the end of the run."""
    with pytest.raises(SystemExit):
        run("exit")


def _request() -> Request:
    """The run as the main process knows it."""
    headers, properties, body, _ = celery_app.amqp.as_task_v2("made-up-id", NAME)
    message = SimpleNamespace(
        headers=headers,
        properties=properties,
        body=body,
        payload=body,
        delivery_info={},
    )
    return Request(message, app=celery_app, decoded=True)


def _error(error: Exception) -> ExceptionInfo:
    try:
        raise error
    except type(error):
        return ExceptionInfo()


def _child_is_lost() -> None:
    _request().on_failure(_error(WorkerLostError("made up")))


def _hard_limit() -> None:
    """Celery calls both, and each sends ``task_failure``."""
    request = _request()
    request.on_timeout(soft=False, timeout=300)
    request.on_failure(_error(TimeLimitExceeded(300)))


# Runs that finished


def test_a_run_whose_end_is_not_written_is_not_lost_for_the_next_child(
    counter_store: CounterStore,
    clock: Clock,
    worker: Worker,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _run_without_its_end(counter_store, clock, monkeypatch)
    clock.move(31)

    worker.new_child()
    clock.move(1)
    run()

    assert _unfinished(counter_store) == 0
    assert task_counters.LAST_UNFINISHED not in counter_store.hashes


def test_a_run_whose_end_is_not_written_is_not_lost_after_its_limit(
    counter_store: CounterStore,
    clock: Clock,
    worker: Worker,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The next run is long, and its start falls in the pause. So the entry
    grows older than the limit of its own task."""
    _run_without_its_end(counter_store, clock, monkeypatch)

    worker.beats(20 * MINUTE)

    assert _unfinished(counter_store) == 0
    # A child may start its next run at any time, so only a child of this
    # worker touches the entry.
    assert counter_store.hashes[task_counters.RUNNING]


def test_what_a_worker_left_behind_does_not_count_when_it_is_killed(
    counter_store: CounterStore,
    clock: Clock,
    worker: Worker,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _run_without_its_end(counter_store, clock, monkeypatch)
    worker.beats(10 * MINUTE)

    Worker(clock).beats(20 * MINUTE)

    assert _unfinished(counter_store) == 0
    assert task_counters.RUNNING not in counter_store.hashes


def test_a_worker_that_stops_well_leaves_no_entry(
    counter_store: CounterStore,
    clock: Clock,
    worker: Worker,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _run_without_its_end(counter_store, clock, monkeypatch)
    clock.move(31)

    worker.be_main()
    signals.worker_shutdown.send(sender=None)

    assert task_counters.RUNNING not in counter_store.hashes


# Runs that did not


@pytest.mark.parametrize("lost", [_child_is_lost, _hard_limit])
def test_a_lost_run_is_counted_once_by_its_own_main_process(
    counter_store: CounterStore,
    clock: Clock,
    worker: Worker,
    lost: Callable[[], None],
) -> None:
    _dies()
    worker.be_main()

    lost()

    assert _unfinished(counter_store) == 1
    assert NAME in counter_store.hashes[task_counters.LAST_UNFINISHED]

    # A new child takes the place. It has not run anything yet.
    worker.new_child()
    assert task_counters.RUNNING not in counter_store.hashes
    clock.move(1)
    run()
    worker.beats(10 * MINUTE)
    # Then the worker is killed, and two others look for lost runs.
    Worker(clock).beats(10 * MINUTE)
    Worker(clock).beats(10 * MINUTE)

    assert _unfinished(counter_store) == 1
