"""Runs a task as a worker's child process does, for tests of the task
counters (#807). Celery's own tracer sends the real signals. Made-up data
only."""

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from typing import Any

import pytest
from billiard.exceptions import SoftTimeLimitExceeded
from celery import Task, shared_task, signals
from celery.app.trace import build_tracer
from celery.exceptions import Ignore, Reject

from config import celery_app, task_counters

NAME = "config.tests.made_up_counted_task"
# None of these may reach the counters. Each holds the text that the privacy
# test of the Operations dashboard looks for.
TASK_ID = "zqmark-task-id"
HOST = "celery@zqmark-host"
RESULT = "zqmark result"


@shared_task(bind=True, name=NAME, time_limit=300, max_retries=5)
def made_up_counted_task(self: "Task[..., Any]", outcome: str = "ok") -> str:
    """Ends as ``outcome`` says. Its error repeats the argument."""
    match outcome:
        case "ok":
            return RESULT
        case "retry":
            raise self.retry(countdown=60)
        case "ignore":
            raise Ignore
        case "reject":
            raise Reject(outcome, requeue=False)
        case "exit":
            raise SystemExit(1)
        case "soft limit":
            raise SoftTimeLimitExceeded
        case "nested":
            made_up_counted_task.apply()
            return outcome
    raise RuntimeError(f"made-up failure for {outcome}")


def run(
    outcome: str = "ok",
    *,
    entry: str = "",
    task: Any = None,
    headers: Mapping[str, Any] | None = None,
) -> None:
    """One run in this process, sent by beat when ``entry`` is given. An
    empty ``outcome`` is for a task without arguments. A worker merges the
    message's ``headers`` into the request, as here."""
    task = task or made_up_counted_task
    request: dict[str, Any] = {
        "id": TASK_ID,
        "delivery_info": {"routing_key": "default"},
        "hostname": HOST,
        "is_eager": False,
        **(headers or {}),
    }
    if entry:
        request["periodic_task_name"] = entry
    trace = build_tracer(task.name, task, app=celery_app)
    trace(TASK_ID, [outcome] if outcome else [], {}, request)


@contextmanager
def child_process(slot: int = 0) -> Iterator[None]:
    """This process counts as a new child of the worker while inside."""
    task_counters.main_started()
    task_counters.child_started(slot)
    try:
        yield
    finally:
        task_counters.forget()


@contextmanager
def main_process(slot: int = 0) -> Iterator[None]:
    """The main process of the child that this process was. After it, this
    process is a new child in ``slot``, as when the old one is gone."""
    assert task_counters._child is not None
    token, _, _ = task_counters._child.field.partition(":")
    task_counters._child = None
    # Its writes have worked for long, so it looks for lost runs at once.
    task_counters._main = task_counters._Main(
        token, concurrency=1, working_since=float("-inf")
    )
    yield
    task_counters.child_started(slot)


def replace_child(slot: int = 0) -> None:
    """The worker starts a new child in the slot of one that is gone."""
    with main_process(slot):
        pass


def report_lost(error: Exception, task_id: str = TASK_ID) -> None:
    """The signal that Celery's main process sends for a run that was lost,
    with the request of the run ``TASK_ID``."""
    made_up_counted_task.push_request(id=TASK_ID)
    try:
        signals.task_failure.send(
            sender=made_up_counted_task, task_id=task_id, exception=error
        )
    finally:
        made_up_counted_task.pop_request()


@pytest.fixture
def child() -> Iterator[None]:
    with child_process():
        yield
