"""Celery worker and beat logging (#66, ADR 0076). Made-up data only.

Celery does not set up logging of its own: a ``setup_logging`` receiver
applies ``settings.LOGGING``, so worker and beat write the same JSON lines
as the web process, and Celery neither replaces the root handlers nor
sends stdout to a logger. A record logged inside a task carries the
task's name, id, and queue (the delivery's routing key).
"""

import json
import logging
import sys
from collections.abc import Iterator
from typing import Any

import pytest
from celery.signals import setup_logging

from config import celery_app
from config import logging as open_logging
from config.celery import ping


@pytest.fixture
def bare_root() -> Iterator[logging.Logger]:
    """The root logger with no handlers; restored afterwards."""
    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    for handler in handlers:
        root.removeHandler(handler)
    yield root
    for handler in root.handlers[:]:
        root.removeHandler(handler)
    for handler in handlers:
        root.addHandler(handler)
    root.setLevel(level)


@pytest.fixture
def fresh_celery_logging() -> Iterator[None]:
    """Let Celery's log setup run again, as at worker start."""
    log: Any = celery_app.log  # Celery's stubs make already_setup a ClassVar.
    before = log.already_setup
    log.already_setup = False
    yield
    log.already_setup = before


def _json_handlers(root: logging.Logger) -> list[logging.Handler]:
    return [
        h
        for h in root.handlers
        if isinstance(h, open_logging.StdoutHandler)
        and isinstance(h.formatter, open_logging.JsonFormatter)
    ]


def test_the_setup_logging_signal_applies_the_open_config(
    bare_root: logging.Logger,
) -> None:
    setup_logging.send(sender=None, loglevel=logging.DEBUG, logfile=None)

    assert len(_json_handlers(bare_root)) == 1
    assert bare_root.level == logging.WARNING


@pytest.mark.usefixtures("fresh_celery_logging")
def test_celery_setup_keeps_the_open_config_and_stdout(
    bare_root: logging.Logger,
) -> None:
    stdout = sys.stdout

    handled = celery_app.log.setup(
        loglevel=logging.INFO, redirect_stdouts=True, redirect_level="WARNING"
    )

    assert handled
    assert sys.stdout is stdout
    assert len(_json_handlers(bare_root)) == 1


def _log_in_task(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    seen: list[Any] = []

    def run() -> str:
        seen.append(open_logging.task_context.get())
        logging.getLogger("config.tests.made_up_task").info("inside the task")
        return "pong"

    monkeypatch.setattr(ping, "run", run)
    return seen


def _task_lines(capsys: pytest.CaptureFixture[str]) -> list[dict[str, Any]]:
    entries = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    return [e for e in entries if e["logger"] == "config.tests.made_up_task"]


def test_a_record_in_a_task_carries_its_name_id_and_queue(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _log_in_task(monkeypatch)
    capsys.readouterr()

    result = ping.apply(task_id="made-up-task-id", routing_key="ratings")

    assert result.get() == "pong"
    (entry,) = _task_lines(capsys)
    assert entry["task_name"] == "config.ping"
    assert entry["task_id"] == "made-up-task-id"
    assert entry["queue"] == "ratings"


def test_a_task_without_a_routing_key_logs_no_queue(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _log_in_task(monkeypatch)
    capsys.readouterr()

    ping.apply(task_id="made-up-task-id")

    (entry,) = _task_lines(capsys)
    assert entry["task_name"] == "config.ping"
    assert "queue" not in entry


def test_the_task_context_is_reset_after_the_task(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen = _log_in_task(monkeypatch)

    ping.apply(task_id="made-up-task-id", routing_key="default")

    assert seen[0] is not None
    assert open_logging.task_context.get() is None


def test_a_failing_task_still_resets_the_context(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def run() -> str:
        raise RuntimeError("made-up failure")

    monkeypatch.setattr(ping, "run", run)

    # The test settings propagate eager task errors.
    with pytest.raises(RuntimeError):
        ping.apply(task_id="made-up-task-id", routing_key="default")

    assert open_logging.task_context.get() is None
