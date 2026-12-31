"""Counting in Valkey never breaks or holds up the work it counts (#807,
ADR 0165, OD18). The faults are real sockets on this machine. Made-up data
only."""

import os
import socket
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import closing
from typing import Any

import pytest
from celery.exceptions import SoftTimeLimitExceeded

from config import counters
from config.tests.counter_store import CounterStore, wait_for_the_helper

LOGGER = "config.counters"
SECRET = "robin.quillfeather"
# The first import, before the autouse fixture replaces it.
REAL_CONNECT = counters._connect
COUNT = [("HINCRBY", "made-up", "started", 1)]
# The limit, and what a busy machine may add to it.
WAIT = counters.WAIT_SECONDS
SLOW = counters.SLOW_SECONDS
AT_MOST = WAIT + 0.2


def _took(work: Callable[[], object]) -> float:
    began = time.monotonic()
    work()
    return time.monotonic() - began


def _warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == LOGGER]


# What it writes


def test_od18_the_limits_are_a_quarter_and_a_tenth_of_a_second() -> None:
    assert WAIT == 0.25
    assert SLOW == 0.1


def test_a_window_is_five_minutes_and_named_by_its_start() -> None:
    assert counters.window_key("worker", 1_767_000_299.9) == (
        "open-counters:worker:1767000000"
    )
    assert counters.window_key("worker", 1_767_000_300) == (
        "open-counters:worker:1767000300"
    )


@pytest.mark.parametrize("helper", [True, False])
def test_a_write_runs_the_commands_and_returns_the_replies(
    counter_store: CounterStore, helper: bool
) -> None:
    replies = counters.write([*COUNT, ("HGET", "made-up", "none")], helper=helper)

    assert replies == [1, None]
    assert counter_store.hashes == {"made-up": {"started": "1"}}
    assert counter_store.calls == 1


def test_a_read_returns_the_replies(counter_store: CounterStore) -> None:
    counters.write(COUNT)

    assert counters.read([("HGETALL", "made-up")]) == [{"started": "1"}]


def test_a_read_raises_and_ignores_the_pause(counter_store: CounterStore) -> None:
    counter_store.error = ConnectionError(SECRET)
    counters.write(COUNT)

    with pytest.raises(ConnectionError):
        counters.read([("HGETALL", "made-up")])

    counter_store.error = None
    assert counters.read([("HGETALL", "made-up")]) == [{}]


def test_the_connection_is_the_one_in_settings(settings: Any) -> None:
    client = REAL_CONNECT(0.25)
    options = client.connection_pool.connection_kwargs

    assert options["socket_timeout"] == options["socket_connect_timeout"] == 0.25
    assert options["retry"].get_retries() == 1


def test_a_tls_connection_checks_the_certificate(
    settings: Any,
) -> None:
    settings.REDIS_URL = "rediss://:made-up@valkey.example.org:6380/0"

    connection: Any = REAL_CONNECT(0.25).connection_pool.make_connection()

    assert int(connection.cert_reqs) == 2
    assert connection.check_hostname


# Faults


@pytest.mark.parametrize("helper", [True, False])
def test_od18_a_failure_is_logged_by_class_and_stops_counting_for_30_seconds(
    counter_store: CounterStore,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    helper: bool,
) -> None:
    now = [1000.0]
    monkeypatch.setattr(counters, "_clock", lambda: now[0])
    counter_store.error = ConnectionError(SECRET)

    assert counters.write(COUNT, helper=helper) is None
    counter_store.error = None
    wait_for_the_helper()
    now[0] += 29.9
    assert counters.write(COUNT, helper=helper) is None
    assert counter_store.calls == 1
    now[0] += 0.2
    assert counters.write(COUNT, helper=helper) == [1]

    [message] = _warnings(caplog)
    assert "ConnectionError" in message
    assert SECRET not in caplog.text


@pytest.mark.parametrize("helper", [True, False])
def test_a_failure_opens_a_new_connection_after_the_pause(
    counter_store: CounterStore, monkeypatch: pytest.MonkeyPatch, helper: bool
) -> None:
    now = [1000.0]
    opened: list[float] = []

    def connect(seconds: float) -> CounterStore:
        opened.append(seconds)
        return counter_store

    monkeypatch.setattr(counters, "_clock", lambda: now[0])
    monkeypatch.setattr(counters, "_connect", connect)
    counters.write(COUNT, helper=helper)
    counter_store.error = ConnectionError(SECRET)
    counters.write(COUNT, helper=helper)
    counter_store.error = None
    wait_for_the_helper()
    now[0] += 31
    counters.write(COUNT, helper=helper)

    assert len(opened) == 2


def _helpers() -> set[threading.Thread]:
    return {t for t in threading.enumerate() if t.name == counters.HELPER}


def _refuse(connection: socket.socket) -> None:
    connection.close()


def _never_answer(connection: socket.socket) -> None:
    time.sleep(3)


def _answer_late(connection: socket.socket) -> None:
    connection.recv(4096)
    time.sleep(0.6)
    connection.sendall(b"+OK\r\n+QUEUED\r\n*1\r\n:1\r\n")


def _drip(connection: socket.socket) -> None:
    """Each byte comes in time, and the answer never ends."""
    for _ in range(60):
        connection.sendall(b"+")
        time.sleep(0.05)


@pytest.fixture
def valkey(
    settings: Any, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Callable[[Callable[[socket.socket], None]], None]]:
    """A server on this machine that treats each connection in one way."""
    monkeypatch.setattr(counters, "_connect", REAL_CONNECT)
    monkeypatch.setattr(counters, "WAIT_SECONDS", WAIT)
    servers: list[socket.socket] = []

    def serve(treat: Callable[[socket.socket], None]) -> None:
        server = socket.create_server(("127.0.0.1", 0))
        servers.append(server)
        port = server.getsockname()[1]
        settings.REDIS_URL = f"redis://:{SECRET}@127.0.0.1:{port}/0"

        def one(connection: socket.socket) -> None:
            with closing(connection):
                try:
                    treat(connection)
                except OSError:
                    return

        def accept() -> None:
            while True:
                try:
                    connection, _ = server.accept()
                except OSError:
                    return
                threading.Thread(target=one, args=[connection], daemon=True).start()

        threading.Thread(target=accept, daemon=True).start()

    yield serve
    for server in servers:
        server.close()


@pytest.mark.parametrize("treat", [_refuse, _never_answer, _answer_late, _drip])
def test_od18_a_write_waits_at_most_a_quarter_second_and_then_not_at_all(
    valkey: Callable[[Callable[[socket.socket], None]], None],
    caplog: pytest.LogCaptureFixture,
    treat: Callable[[socket.socket], None],
) -> None:
    valkey(treat)

    assert _took(lambda: counters.write(COUNT)) < AT_MOST
    assert _took(lambda: [counters.write(COUNT) for _ in range(100)]) < 0.1

    assert len(_warnings(caplog)) == 1
    assert SECRET not in caplog.text


def test_od18_a_port_that_refuses_does_not_hold_up_the_caller(
    settings: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(counters, "_connect", REAL_CONNECT)
    with socket.create_server(("127.0.0.1", 0)) as server:
        port = server.getsockname()[1]
    settings.REDIS_URL = f"redis://127.0.0.1:{port}/0"

    for helper in (True, False):
        counters.forget()
        assert _took(lambda h=helper: counters.write(COUNT, helper=h)) < AT_MOST  # type: ignore[misc]


@pytest.mark.parametrize("treat", [_never_answer, _answer_late])
def test_without_a_helper_the_socket_timeouts_end_the_wait(
    valkey: Callable[[Callable[[socket.socket], None]], None],
    treat: Callable[[socket.socket], None],
) -> None:
    valkey(treat)

    assert _took(lambda: counters.write(COUNT, helper=False)) < 0.8


def test_a_helper_that_is_stuck_gets_no_second_one(
    valkey: Callable[[Callable[[socket.socket], None]], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Without this, a Valkey that never ends its answer would add one
    thread each 30 seconds."""
    # An earlier test may have left one that waits for its server.
    others = _helpers()
    now = [1000.0]
    monkeypatch.setattr(counters, "_clock", lambda: now[0])
    valkey(_drip)
    counters.write(COUNT)
    stuck = _helpers() - others
    assert len(stuck) == 1

    now[0] += 31
    counters.write(COUNT)

    assert _helpers() - others == stuck


def test_a_helper_that_is_no_longer_listed_is_still_waited_for(
    counter_store: CounterStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A thread leaves ``threading.enumerate()`` a moment before it ends. A
    wait that looks there can miss it, and the next write then finds a
    helper that is still alive (#936). Here that moment is long."""
    now = [1000.0]
    monkeypatch.setattr(counters, "_clock", lambda: now[0])
    # An earlier test may have left a helper. A wait for that one would hide
    # that this one was missed.
    monkeypatch.setattr(counters, "HELPER", "made-up-helper")
    left, release = threading.Event(), threading.Event()
    delete = threading.Thread._delete  # type: ignore[attr-defined]

    def leave_and_stay_alive(thread: threading.Thread) -> None:
        delete(thread)
        if thread.name == counters.HELPER:
            left.set()
            release.wait(5)

    monkeypatch.setattr(threading.Thread, "_delete", leave_and_stay_alive)
    try:
        assert counters.write(COUNT) == [1]
        counter_store.error = ConnectionError(SECRET)
        assert counters.write(COUNT) is None
        counter_store.error = None
        assert left.wait(5)
        assert counters._writer is not None
        thread = counters._writer.thread
        assert thread is not None
        assert thread not in threading.enumerate()
        assert thread.is_alive()

        threading.Timer(0.2, release.set).start()
        wait_for_the_helper()

        assert not thread.is_alive()
        now[0] += 31
        assert counters.write([("HGET", "made-up", "started")]) == ["1"]
    finally:
        release.set()


def test_a_late_answer_does_not_become_the_answer_of_the_next_write(
    counter_store: CounterStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = [1000.0]
    monkeypatch.setattr(counters, "_clock", lambda: now[0])
    go = threading.Event()
    run = counter_store.run

    def slow(command: tuple[object, ...]) -> object:
        go.wait(2)
        return run(command)

    monkeypatch.setattr(counter_store, "run", slow)
    monkeypatch.setattr(counters, "WAIT_SECONDS", WAIT)
    assert counters.write([("HGET", "made-up", "first")]) is None
    go.set()
    monkeypatch.setattr(counters, "WAIT_SECONDS", 5.0)
    wait_for_the_helper()
    now[0] += 31

    assert counters.write(COUNT) == [1]


def test_the_soft_time_limit_of_a_task_is_not_swallowed(
    counter_store: CounterStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Celery raises it in the main thread, wherever that waits."""

    def stop(self: threading.Event, timeout: float | None = None) -> bool:
        raise SoftTimeLimitExceeded

    counters.write(COUNT)
    with monkeypatch.context() as patch:
        patch.setattr(threading.Event, "wait", stop)
        with pytest.raises(SoftTimeLimitExceeded):
            counters.write(COUNT)


def test_a_forked_process_makes_its_own_connection(
    counter_store: CounterStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    made: list[int] = []

    def connect(seconds: float) -> CounterStore:
        made.append(1)
        return counter_store

    monkeypatch.setattr(counters, "_connect", connect)
    counters.write(COUNT, helper=False)
    counters.write(COUNT, helper=False)
    assert len(made) == 1

    pid = os.getpid()
    monkeypatch.setattr(os, "getpid", lambda: pid + 1)
    counters.write(COUNT, helper=False)
    counters.read(COUNT)

    assert len(made) == 3
