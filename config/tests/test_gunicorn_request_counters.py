"""The hooks of gunicorn.conf.py that count for the Requests tab (#808, ADR
0165), with a real gunicorn on this machine. Made-up data only."""

import json
import logging
import os
import runpy
import socket
import subprocess
import sys
import time
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import suppress
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import requests

from config import request_counters
from config.tests.counter_store import CounterStore
from config.tests.test_settings import LOCAL_DEBUG, _env

BASE_DIR = Path(__file__).resolve().parent.parent.parent
CONF = BASE_DIR / "gunicorn.conf.py"

# The real file, with a store that writes to a file, one path that never
# answers, and a report of the process that forks.
WRAPPER = """
import json, os, runpy, sys, threading, time
conf = runpy.run_path({conf!r})
globals().update({{k: v for k, v in conf.items() if not k.startswith("_")}})
timeout = 2
real_init = conf["post_worker_init"]


def _write(**line):
    with open({out!r}, "a") as file:
        file.write(json.dumps(line) + "\\n")


def post_worker_init(worker):
    from django.middleware.security import SecurityMiddleware

    from config import counters, request_counters

    def write(commands, **options):
        _write(pid=os.getpid(), commands=commands)

    def process_request(self, request):
        if request.path == "/never":
            time.sleep(60)

    counters.write = write
    request_counters.FLUSH_SECONDS = 1
    SecurityMiddleware.process_request = process_request
    real_init(worker)


def child_exit(server, worker):
    from django.conf import settings

    _write(
        threads=threading.active_count(),
        settings=settings.configured,
        loaded="config.request_counters" in sys.modules,
    )
"""


@pytest.fixture
def gunicorn(tmp_path: Path) -> Iterator[tuple[str, Callable[[], list[Any]]]]:
    """Its address, and the lines that its processes wrote."""
    with socket.create_server(("127.0.0.1", 0)) as free:
        port = free.getsockname()[1]
    out = tmp_path / "out.jsonl"
    out.touch()
    wrapper = tmp_path / "wrapper.conf.py"
    wrapper.write_text(WRAPPER.format(conf=str(CONF), out=str(out)))
    env = _env(LOCAL_DEBUG)
    env.update(PORT=str(port), WEB_CONCURRENCY="2")
    process = subprocess.Popen(
        [str(Path(sys.executable).parent / "gunicorn"), "-c", str(wrapper)],
        cwd=BASE_DIR,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    def lines() -> list[Any]:
        return [json.loads(line) for line in out.read_text().splitlines()]

    yield f"http://127.0.0.1:{port}", lines
    process.terminate()
    process.wait(30)


def _get(url: str, timeout: float = 5) -> None:
    with suppress(requests.RequestException):
        requests.get(url, timeout=timeout)


def _wait_until(holds: Callable[[], bool]) -> None:
    until = time.monotonic() + 60
    while not holds():
        assert time.monotonic() < until, "It did not happen in time."
        time.sleep(0.1)


def _counts(lines: list[Any]) -> Counter[str]:
    found: Counter[str] = Counter()
    for line in lines:
        for name, _, *rest in line.get("commands", ()):
            if name == "HINCRBY":
                found[rest[0]] += rest[1]
    return found


def test_two_workers_count_and_a_timeout_is_one_timeout_and_one_restart(
    gunicorn: tuple[str, Callable[[], list[Any]]],
) -> None:
    url, lines = gunicorn
    _wait_until(lambda: len({line["pid"] for line in lines() if "pid" in line}) == 2)
    for _ in range(4):
        _get(f"{url}/nowhere")
    _wait_until(lambda: _counts(lines())["result:other:4xx"] == 4)
    # The first two workers are no restart.
    assert _counts(lines())["restarts"] == 0

    _get(f"{url}/never", timeout=30)

    _wait_until(lambda: len({line["pid"] for line in lines() if "pid" in line}) == 3)
    _wait_until(lambda: _counts(lines())["restarts"] == 1)
    found = _counts(lines())
    assert found["timeouts"] == 1
    # The request that was cut off, and the process while it went on.
    assert found["result:other:5xx"] == found["errors:other"] == 1
    assert found["busy"] >= 1
    # The process that forks has no second thread and loads no settings.
    [arbiter] = [line for line in lines() if "threads" in line]
    assert arbiter == {"threads": 1, "settings": False, "loaded": False}


# The hooks alone


@pytest.fixture
def hooks() -> dict[str, Any]:
    return runpy.run_path(str(CONF))


def _worker(**values: Any) -> Any:
    log = logging.getLogger("made-up")
    worker = {"log": log, "age": 1, "pid": os.getpid(), "booted": True}
    return SimpleNamespace(cfg=SimpleNamespace(workers=2), **(worker | values))


def _counted(store: CounterStore) -> dict[str, str]:
    request_counters.flush()
    return {k: v for fields in store.hashes.values() for k, v in fields.items()}


@pytest.mark.parametrize(
    ("age", "restarts"), [(1, {}), (2, {}), (3, {"restarts": "1"})]
)
def test_only_a_worker_after_the_first_ones_is_a_restart(
    hooks: dict[str, Any],
    counter_store: CounterStore,
    monkeypatch: pytest.MonkeyPatch,
    age: int,
    restarts: dict[str, str],
) -> None:
    started: list[bool] = []
    monkeypatch.setattr(request_counters, "start", lambda: started.append(True))

    hooks["post_worker_init"](_worker(age=age))

    assert started == [True]
    assert _counted(counter_store) == restarts


def test_a_restart_counts_also_when_the_watcher_cannot_start(
    hooks: dict[str, Any],
    counter_store: CounterStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail() -> None:
        raise RuntimeError

    monkeypatch.setattr(request_counters, "start", fail)

    hooks["post_worker_init"](_worker(age=3))

    assert _counted(counter_store) == {"restarts": "1"}


def test_the_end_of_a_worker_writes_what_is_left(
    hooks: dict[str, Any], counter_store: CounterStore
) -> None:
    hooks["worker_abort"](_worker())

    hooks["worker_exit"](None, _worker())

    [fields] = counter_store.hashes.values()
    assert fields == {"timeouts": "1"}


@pytest.mark.parametrize("values", [{"booted": False}, {"pid": 1}])
def test_a_process_without_the_app_counts_nothing(
    hooks: dict[str, Any], counter_store: CounterStore, values: dict[str, Any]
) -> None:
    """gunicorn also calls ``worker_exit`` in the process that forks, for a
    worker that is gone. ``worker_abort`` may come before the app is loaded."""
    request_counters.note("restarts")
    hooks["worker_exit"](None, _worker(**values))
    assert counter_store.calls == 0

    if "booted" in values:
        hooks["worker_abort"](_worker(**values))
        assert _counted(counter_store) == {"restarts": "1"}


@pytest.mark.parametrize("hook", ["post_worker_init", "worker_abort"])
def test_a_mistake_in_a_hook_never_ends_the_worker(
    hooks: dict[str, Any], monkeypatch: pytest.MonkeyPatch, hook: str
) -> None:
    def fail(*args: object) -> None:
        raise RuntimeError

    monkeypatch.setattr(request_counters, "start", fail)
    monkeypatch.setattr(request_counters, "note", fail)

    hooks[hook](_worker(age=3))
