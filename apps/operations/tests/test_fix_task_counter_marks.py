"""The privacy check of the task counters finds a leak of each kind, from
each kind of process (#807, #818, ADR 0165, OD3). Made-up data only."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

import pytest
from celery import signals
from django.utils import timezone

from apps.operations.tests.dashboard_privacy import (
    MARK,
    check_written,
    recorded_cache,
    run_marked_tasks,
)
from config import counters, task_counters

pytestmark = pytest.mark.django_db

FOUND = "the cache holds marked text"


def _write(text: object) -> None:
    counters.write([("HSET", "made-up", str(text), 1)], helper=False)


@contextmanager
def _receiver(signal: Any, receiver: Callable[..., None]) -> Iterator[None]:
    signal.connect(receiver, weak=False)
    try:
        yield
    finally:
        signal.disconnect(receiver)


def _problems(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> list[str]:
    caplog.clear()
    with recorded_cache(monkeypatch) as cached:
        run_marked_tasks(timezone.now())
    return check_written(cached, caplog.records)


def _task_id(sender: Any = None, task_id: str = "", **kwargs: Any) -> None:
    _write(task_id)


def _host(sender: Any = None, **kwargs: Any) -> None:
    _write(sender.request.hostname)


def _result(result: object = None, **kwargs: Any) -> None:
    _write(result)


@pytest.mark.parametrize(
    ("signal", "leak"),
    [
        (signals.task_prerun, _task_id),
        (signals.task_success, _host),
        (signals.task_success, _result),
    ],
)
def test_od3_a_leak_from_a_child_process_is_found(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    signal: Any,
    leak: Callable[..., None],
) -> None:
    assert _problems(monkeypatch, caplog) == []

    with _receiver(signal, leak):
        problems = _problems(monkeypatch, caplog)

    assert any(problem.startswith(FOUND) for problem in problems)


def test_od3_a_task_id_from_the_main_process_is_found(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def leak(sender: Any = None, task_id: str = "", **kwargs: Any) -> None:
        if task_counters._main is not None:
            _write(task_id)

    with _receiver(signals.task_failure, leak):
        problems = _problems(monkeypatch, caplog)

    assert any(problem.startswith(FOUND) for problem in problems)


def test_od3_what_a_worker_writes_as_it_stops_is_checked(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    real = task_counters.main_stopped

    def leaking() -> None:
        _write(MARK)
        real()

    monkeypatch.setattr(task_counters, "main_stopped", leaking)

    problems = _problems(monkeypatch, caplog)

    assert any(problem.startswith(FOUND) for problem in problems)


def test_a_lost_run_of_each_kind_is_checked(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """One that Celery reports, and one of another worker that is gone."""
    with recorded_cache(monkeypatch) as cached:
        run_marked_tasks(timezone.now())

    counted = [text for text in cached if "unfinished:" in text]
    assert len(counted) == 2
