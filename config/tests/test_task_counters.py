"""What the worker counts about each task run (#807, ADR 0165: OD2, OD3,
OD18, OD23). The runs go through Celery's own tracer and signals. Made-up
data only."""

import logging
import re
import threading
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest
from billiard.einfo import ExceptionInfo
from celery import signals
from celery.exceptions import Reject, TimeLimitExceeded, WorkerLostError
from celery.worker import state as worker_state
from celery.worker.request import Request
from django.conf import settings as django_settings

from config import celery_app, counters, task_counters
from config.tests.counted_tasks import (  # noqa: F401 - child is a fixture
    HOST,
    NAME,
    RESULT,
    TASK_ID,
    child,
    child_process,
    made_up_counted_task,
    replace_child,
    report_lost,
    run,
)
from config.tests.counter_store import CounterStore

NOW = datetime(2026, 3, 9, 12, 2, 30, tzinfo=UTC).timestamp()
WINDOW = f"open-counters:worker:{int(NOW) - 150}"
ENTRY = "worker-heartbeat"
SECRET = "robin.quillfeather@example.org"


class Clock:
    """The wall clock and the monotonic clock, moved together."""

    def __init__(self) -> None:
        self.now = NOW

    def move(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture(autouse=True)
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    clock = Clock()
    monkeypatch.setattr(task_counters, "_time", lambda: clock.now)
    monkeypatch.setattr(task_counters, "_clock", lambda: clock.now)
    monkeypatch.setattr(counters, "_clock", lambda: clock.now)
    monkeypatch.setattr(
        task_counters, "LABELS", (*task_counters.TASK_NAMES, NAME, task_counters.OTHER)
    )
    return clock


def _counts(store: CounterStore, window: str = WINDOW) -> dict[str, int]:
    return {
        field: int(value)
        for field, value in store.hashes.get(window, {}).items()
        if not field.startswith("ms:")
    }


# Names


def test_od2_every_task_of_open_is_named() -> None:
    celery_app.autodiscover_tasks(force=True)
    registered = {
        name
        for name, task in celery_app.tasks.items()
        if not name.startswith("celery.") and ".tests." not in task.__module__
    }

    assert set(task_counters.TASK_NAMES) == registered


# In a child


@pytest.mark.usefixtures("child")
@pytest.mark.parametrize(
    ("outcome", "counted"),
    [
        ("ok", {"succeeded": 1}),
        ("made-up", {"failed": 1}),
        ("soft limit", {"failed": 1}),
        ("retry", {"retried": 1}),
        ("ignore", {}),
        ("reject", {}),
        # The run inside it is eager, so it counts as part of this one.
        ("nested", {"succeeded": 1}),
    ],
)
def test_a_run_counts_its_start_and_its_outcome(
    counter_store: CounterStore,
    monkeypatch: pytest.MonkeyPatch,
    outcome: str,
    counted: dict[str, int],
) -> None:
    monkeypatch.setattr(made_up_counted_task, "apply_async", lambda *a, **k: None)

    run(outcome)

    assert _counts(counter_store) == {
        f"started:{NAME}": 1,
        **{f"{name}:{NAME}": count for name, count in counted.items()},
    }
    assert task_counters.RUNNING not in counter_store.hashes
    assert counter_store.expires[WINDOW] == counters.KEEP_SECONDS


@pytest.mark.usefixtures("child")
def test_the_run_time_adds_up_in_milliseconds(
    counter_store: CounterStore, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        made_up_counted_task, "run", lambda outcome: clock.move(float(outcome))
    )

    run("1.25")
    run("2")

    assert counter_store.hashes[WINDOW][f"ms:{NAME}"] == "3250"


@pytest.mark.usefixtures("child")
def test_od2_a_task_that_is_not_listed_counts_as_other(
    counter_store: CounterStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(task_counters, "LABELS", ("config.ping", "other"))

    run()

    assert _counts(counter_store) == {"started:other": 1, "succeeded:other": 1}


@pytest.mark.usefixtures("child")
def test_each_task_run_costs_two_calls(counter_store: CounterStore) -> None:
    before = counter_store.calls

    run(entry=ENTRY)

    assert counter_store.calls - before == 2


@pytest.mark.usefixtures("child")
def test_a_run_that_beat_sent_stores_when_its_entry_started(
    counter_store: CounterStore,
) -> None:
    run()
    assert task_counters.LAST_START not in counter_store.hashes

    run(entry=ENTRY)

    assert counter_store.hashes[task_counters.LAST_START] == {ENTRY: str(int(NOW))}
    assert counter_store.expires[task_counters.LAST_START] >= 30 * 24 * 3600


def test_nothing_outside_a_worker_child_counts(counter_store: CounterStore) -> None:
    run()
    made_up_counted_task.apply()

    assert counter_store.calls == 0


@pytest.mark.usefixtures("child")
def test_an_eager_run_does_not_count(counter_store: CounterStore) -> None:
    made_up_counted_task.apply()

    assert counter_store.hashes == {}


@pytest.mark.usefixtures("child")
def test_od3_no_argument_error_id_or_host_is_stored_or_logged(
    counter_store: CounterStore, caplog: pytest.LogCaptureFixture
) -> None:
    run(SECRET, entry=ENTRY)
    with child_process():
        run(SECRET)
    counter_store.error = RuntimeError(SECRET)
    caplog.clear()
    logger = logging.getLogger("celery.app.trace")
    logger.disabled = True
    run()
    logger.disabled = False

    written = "\n".join(counter_store.written)
    for text in (SECRET, TASK_ID, HOST, RESULT):
        assert text not in written
        assert text not in caplog.text
    allowed = re.compile(
        r"open-counters:(worker:\d+|running|last-start)"
        rf" ((started|failed|ms):{re.escape(NAME)} \d+"
        rf"|[0-9a-f]{{16}}:0( {re.escape(NAME)}\|\d+)?|{ENTRY} \d+|\d+)"
    )
    assert not [line for line in counter_store.written if not allowed.fullmatch(line)]


# Runs that never finished


def _wait_for_the_helper() -> None:
    """In the 30 seconds of a real pause the old thread has long ended."""
    for thread in threading.enumerate():
        if thread.name == counters.HELPER:
            thread.join(2)


def _dies(outcome: str = "exit") -> None:
    """A run whose process ends without the end of the run."""
    with pytest.raises(SystemExit):
        run(outcome)


def test_a_child_empties_the_slot_of_the_one_before_it(
    counter_store: CounterStore, clock: Clock
) -> None:
    """The run in it is over. The main process counts it, not this one."""
    with child_process():
        _dies()
        assert counter_store.hashes[task_counters.RUNNING]
        clock.move(400)

        replace_child()

    assert task_counters.RUNNING not in counter_store.hashes
    assert task_counters.LAST_UNFINISHED not in counter_store.hashes


@pytest.mark.usefixtures("child")
def test_a_run_whose_end_was_not_written_did_finish(
    counter_store: CounterStore, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock.move(1)

    def fail(outcome: str) -> None:
        counter_store.error = ConnectionError(SECRET)

    with monkeypatch.context() as patch:
        patch.setattr(made_up_counted_task, "run", fail)
        run()
    # Still paused: neither end of this run is written.
    counter_store.error = None
    run()
    _wait_for_the_helper()
    clock.move(31)
    run()

    assert _counts(counter_store) == {f"started:{NAME}": 2, f"succeeded:{NAME}": 1}
    assert task_counters.LAST_UNFINISHED not in counter_store.hashes


@pytest.mark.parametrize(
    ("error", "task_id", "count"),
    [
        (TimeLimitExceeded(300), TASK_ID, 1),
        (WorkerLostError("made up"), TASK_ID, 1),
        # The other signal of a hard time limit has no request of the run.
        (TimeLimitExceeded(300), "another", 0),
        # A message that is rejected ran to its end.
        (Reject("made up"), TASK_ID, 0),
    ],
)
def test_the_main_process_counts_the_runs_that_celery_lost(
    counter_store: CounterStore,
    main: list[int],
    error: Exception,
    task_id: str,
    count: int,
) -> None:
    report_lost(error, task_id)

    assert _counts(counter_store) == ({f"unfinished:{NAME}": 1} if count else {})
    assert counter_store.hashes.get(task_counters.LAST_UNFINISHED) == (
        {NAME: str(int(NOW))} if count else None
    )


@pytest.mark.usefixtures("child")
def test_a_child_counts_no_lost_run(counter_store: CounterStore) -> None:
    report_lost(WorkerLostError("made up"))

    assert counter_store.hashes == {}


@pytest.mark.usefixtures("child")
def test_an_expired_message_counts_as_nothing(counter_store: CounterStore) -> None:
    """``send-due-webhook-events`` leaves some behind each long replay."""
    message = SimpleNamespace(
        headers={
            "id": "made-up",
            "task": NAME,
            "expires": "2026-03-09T11:00:00+00:00",
        },
        delivery_info={"routing_key": "default"},
        properties={},
        content_type="application/json",
        content_encoding="utf-8",
        payload=([], {}, {}),
        body="[[], {}, {}]",
        acknowledged=False,
        ack_log_error=lambda *args, **kwargs: None,
    )
    revoked: list[bool] = []

    def on_revoked(expired: bool, **kwargs: Any) -> None:
        revoked.append(expired)

    signals.task_revoked.connect(on_revoked)
    request = Request(
        message, app=celery_app, hostname="made-up", eventer=None, connection_errors=()
    )

    before = counter_store.calls

    assert request.revoked()

    signals.task_revoked.disconnect(on_revoked)
    assert revoked == [True]
    assert counter_store.calls == before


# The main process


@pytest.fixture
def main(monkeypatch: pytest.MonkeyPatch) -> Any:
    active: list[int] = []
    monkeypatch.setattr(worker_state, "active_requests", active)
    task_counters.main_started()
    task_counters.main_ready(1)
    yield active
    task_counters.forget()


def _beats(clock: Clock, seconds: float) -> None:
    """The signal that Celery sends every 2 seconds."""
    for _ in range(int(seconds // 2)):
        signals.heartbeat_sent.send(sender=None)
        clock.move(2)


def test_od23_a_quiet_worker_still_marks_each_window(
    counter_store: CounterStore, clock: Clock, main: list[int]
) -> None:
    _beats(clock, 10 * 60)

    windows = sorted(key for key in counter_store.hashes if ":worker:" in key)
    assert len(windows) == 3
    # The whole window in the middle: 150 marks, 2 seconds apart.
    assert counter_store.hashes[windows[1]] == {"ticks": "150", "busy": "0"}
    assert counter_store.expires[windows[1]] == counters.KEEP_SECONDS


def test_the_main_process_measures_how_busy_the_children_are(
    counter_store: CounterStore, clock: Clock, main: list[int]
) -> None:
    clock.move(150)
    _beats(clock, 60)
    main.append(1)
    # Two reserved at once cannot make one process busier than busy.
    main.append(2)
    _beats(clock, 60)
    main.clear()
    _beats(clock, 180)
    window = counters.window_key("worker", clock.now - 1)
    _beats(clock, 2)

    assert counter_store.hashes[window] == {"ticks": "150", "busy": "30"}


def test_the_main_process_writes_at_most_twice_a_minute(
    counter_store: CounterStore, clock: Clock, main: list[int]
) -> None:
    """And looks for lost runs once in each 5 minutes."""
    _beats(clock, 60 * 5)
    before = counter_store.calls
    _beats(clock, 60 * 10)

    # Each window may end between two of them.
    assert counter_store.calls - before <= 2 * 10 + 2 + 2


def test_the_main_process_starts_no_thread(
    counter_store: CounterStore,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    clock: Clock,
    main: list[int],
) -> None:
    """It forks each new child, and a fork beside a thread can hang."""
    seen: list[tuple[str, bool]] = []
    write = counters.write

    def spy(commands: Any, *, helper: bool = True, **kwargs: Any) -> Any:
        text = " ".join(str(part) for command in commands for part in command)
        seen.append((text, helper))
        return write(commands, helper=helper, **kwargs)

    monkeypatch.setattr(counters, "write", spy)
    _set_running(counter_store, "gone:0", NOW - 60)
    _beats(clock, 700)

    # The sign of life, and the three writes of a clean-up.
    for part in (
        f"HSET {task_counters.WORKERS}",
        f"HGETALL {task_counters.RUNNING}",
        f"HDEL {task_counters.RUNNING} gone:0",
        f"unfinished:{NAME}",
    ):
        assert any(part in text for text, _ in seen), part
    before = len(seen)
    report_lost(WorkerLostError("made up"))
    assert [f"unfinished:{NAME}" in text for text, _ in seen[before:]] == [True]
    before = len(seen)
    signals.worker_shutdown.send(sender=None)
    assert len(seen) == before + 1

    assert not [text for text, helper in seen if helper]
    # An error in a receiver is only logged, and would hide a write.
    assert "A task was not counted" not in caplog.text


def _set_running(store: CounterStore, field: str, started: float) -> None:
    store.hashes.setdefault(task_counters.RUNNING, {})[field] = (
        f"{NAME}|{int(started * 1000)}"
    )


def test_a_run_of_a_worker_that_is_gone_is_counted_once(
    counter_store: CounterStore, clock: Clock, main: list[int]
) -> None:
    _set_running(counter_store, "gone:0", NOW - 60)
    counter_store.hashes[task_counters.WORKERS] = {"gone": str(int(NOW - 30))}

    _beats(clock, 10 * 60)
    # Another worker looks too.
    task_counters.main_started()
    task_counters.main_ready(1)
    _beats(clock, 10 * 60)

    unfinished = [
        window[f"unfinished:{NAME}"]
        for window in counter_store.hashes.values()
        if f"unfinished:{NAME}" in window
    ]
    assert unfinished == ["1"]
    assert task_counters.RUNNING not in counter_store.hashes
    assert counter_store.hashes[task_counters.LAST_UNFINISHED] == {
        NAME: str(int(NOW - 30))
    }


def test_a_long_run_of_a_living_worker_is_not_lost(
    counter_store: CounterStore, clock: Clock, main: list[int]
) -> None:
    """A rating replay may take 30 minutes. The main process goes on."""
    replay = "apps.ratings.tasks.replay_ratings"
    with child_process():
        pass
    task_counters.main_started()
    task_counters.main_ready(1)
    _beats(clock, 2)
    [token] = counter_store.hashes[task_counters.WORKERS]
    counter_store.hashes[task_counters.RUNNING] = {
        f"{token}:0": f"{replay}|{int(clock.now * 1000)}"
    }

    _beats(clock, 29 * 60)

    assert counter_store.hashes[task_counters.RUNNING]
    assert task_counters.LAST_UNFINISHED not in counter_store.hashes


def test_a_worker_that_stops_well_leaves_no_token(
    counter_store: CounterStore, clock: Clock, main: list[int]
) -> None:
    _beats(clock, 10)
    assert counter_store.hashes[task_counters.WORKERS]

    signals.worker_shutdown.send(sender=None)
    signals.heartbeat_sent.send(sender=None)

    assert task_counters.WORKERS not in counter_store.hashes


def test_a_token_that_is_a_day_old_goes(
    counter_store: CounterStore, clock: Clock, main: list[int]
) -> None:
    counter_store.hashes[task_counters.WORKERS] = {
        "old": str(int(NOW - 25 * 3600)),
        "recent": str(int(NOW - 3600)),
    }

    _beats(clock, 5 * 60)

    workers = counter_store.hashes[task_counters.WORKERS]
    assert "old" not in workers
    assert len(workers) == 2


def test_a_worker_that_is_stopped_cold_leaves_its_runs_to_be_counted(
    counter_store: CounterStore,
    clock: Clock,
    main: list[int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _beats(clock, 2)
    [token] = counter_store.hashes[task_counters.WORKERS]
    _set_running(counter_store, f"{token}:0", clock.now)
    # Celery has already forgotten the runs that it cut off.
    monkeypatch.setattr(worker_state, "should_terminate", True)

    signals.worker_shutdown.send(sender=None)

    assert counter_store.hashes[task_counters.RUNNING]
    assert task_counters.WORKERS not in counter_store.hashes


def test_a_run_that_goes_on_after_the_stop_stays(
    counter_store: CounterStore, clock: Clock, main: list[int]
) -> None:
    _beats(clock, 2)
    [token] = counter_store.hashes[task_counters.WORKERS]
    _set_running(counter_store, f"{token}:0", clock.now)
    main.append(1)

    signals.worker_shutdown.send(sender=None)

    assert counter_store.hashes[task_counters.RUNNING]


@pytest.mark.parametrize(
    ("started", "seen", "state"),
    [
        (NOW - 60, NOW - 10, "running"),
        (NOW - 170, NOW - 170, "running"),
        (NOW - 190, NOW - 190, "lost"),
        # The first run of a new worker, before its first sign of life.
        (NOW - 100, None, "running"),
        (NOW - 190, None, "lost"),
        # The hard time limit is 300 seconds, and 2 minutes are added.
        (NOW - 419, NOW, "running"),
        (NOW - 421, NOW, "left behind"),
        # The worker is gone, and lived for so long after the start.
        (NOW - 1419, NOW - 1000, "lost"),
        (NOW - 1421, NOW - 1000, "left behind"),
    ],
)
def test_what_an_entry_says(started: float, seen: float | None, state: str) -> None:
    entry = task_counters.Entry("w", "w:0", NAME, started)
    workers = {} if seen is None else {"w": seen}

    assert task_counters.entry_state(entry, workers, NOW).value == state


def test_a_stored_run_that_cannot_be_read_is_left_out() -> None:
    entries = task_counters.entries(
        {"a:0": f"{NAME}|1000", "b:0": "made up", "c": f"{NAME}|x", "d:0": "gone|2000"}
    )

    assert [(e.worker, e.label, e.started) for e in entries] == [
        ("a", NAME, 1.0),
        ("d", "other", 2.0),
    ]


# Faults


@pytest.mark.usefixtures("child")
@pytest.mark.parametrize("outcome", ["ok", "made-up"])
def test_od18_a_run_goes_on_when_nothing_can_be_counted(
    counter_store: CounterStore, monkeypatch: pytest.MonkeyPatch, outcome: str
) -> None:
    seen: list[str] = []
    monkeypatch.setattr(
        made_up_counted_task, "run", lambda outcome: seen.append(outcome)
    )
    counter_store.error = ConnectionError(SECRET)

    run(outcome)

    assert seen == [outcome]


@pytest.mark.usefixtures("child")
def test_od18_an_error_in_the_counting_code_changes_no_run(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    seen: list[str] = []
    monkeypatch.setattr(made_up_counted_task, "run", seen.append)

    def broken(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError(SECRET)

    monkeypatch.setattr(counters, "write", broken)

    run("ok")

    assert seen == ["ok"]
    assert "RuntimeError" in caplog.text
    assert SECRET not in caplog.text


# What this relies on in Celery


def test_the_signals_have_their_receivers() -> None:
    """Celery's heart sends ``heartbeat_sent`` only when it has a receiver
    as it starts."""
    for signal in (
        signals.heartbeat_sent,
        signals.worker_init,
        signals.worker_ready,
        signals.worker_shutdown,
        signals.worker_process_init,
        signals.task_retry,
    ):
        names = [getattr(ref(), "__module__", "") for _, ref in signal.receivers]
        assert "config.celery" in names


def test_the_heart_of_celery_sends_the_signal() -> None:
    from celery.worker.heartbeat import Heart

    seen: list[object] = []

    def on_sent(sender: object, **kwargs: Any) -> None:
        seen.append(sender)

    signals.heartbeat_sent.connect(on_sent)
    eventer = SimpleNamespace(
        on_enabled=set(), on_disabled=set(), enabled=True, send=lambda *a, **k: None
    )
    timer = SimpleNamespace(call_repeatedly=lambda *args: "made up")
    heart: Any = Heart(timer, eventer)
    heart.start()
    signals.heartbeat_sent.disconnect(on_sent)

    assert seen == [heart]
    assert heart.interval == 2.0


def test_a_child_process_knows_its_slot() -> None:
    """A replacement child gets the index of the one that died."""
    from billiard.pool import Pool

    pool: Any = Pool(2)
    try:
        assert [process.index for process in pool._pool] == [0, 1]
    finally:
        pool.terminate()
        pool.join()


def test_no_run_can_outlive_the_state_of_the_runs() -> None:
    limits = [django_settings.CELERY_TASK_TIME_LIMIT]
    limits += [t.time_limit for t in celery_app.tasks.values() if t.time_limit]

    assert max(limits) < task_counters.STATE_SECONDS


def test_the_made_up_failure_has_an_error_text() -> None:
    """Without this, the privacy test above would look for nothing."""
    with pytest.raises(RuntimeError, match=re.escape(SECRET)) as raised:
        made_up_counted_task.run(SECRET)
    assert SECRET in str(ExceptionInfo(raised._excinfo))
