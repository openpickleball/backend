"""What the worker counts about its tasks (#807, ADR 0165, OD18 and OD23).

The signal receivers in ``config/celery.py`` call this module, in two kinds
of process:

- **A child process** runs the tasks. It counts each start, each outcome,
  and the run time, by the task's name, in the hash of the current 5
  minutes. While a run goes on, one field in ``RUNNING`` names the task and
  its start. The field belongs to the child's slot, which a replacement
  child takes over. So a child that finds an older run there knows that it
  never finished.
- **The main process** starts the children and never runs a task. It goes
  on while a long task holds a child, so it marks each 5 minutes as counted
  (``ticks``), measures how many children are busy, and tells that the
  worker is alive (``WORKERS``). It also looks for runs that no child will
  find: those of a worker that is gone, and those past their time limit.

A run that is stopped at its hard time limit, or whose process is killed,
counts as "unfinished" and not as failed. Celery reports it in the main
process, and that report is left out here, or it would count twice. A
message that expired before it ran counts as nothing: it is no failure.

Everything stored is a task's or entry's name from code, a number, a time,
or a random token that stands for one start of a worker. Never an argument,
a result, a task id, an error's text, or a host name (OD3). A name that is
not in ``LABELS`` counts as ``other`` (OD2).
"""

import logging
import secrets
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from functools import wraps
from typing import Any, Final

from billiard.process import current_process
from celery.exceptions import SoftTimeLimitExceeded
from celery.worker import state as worker_state
from django.conf import settings

from config import counters, scheduled_jobs
from config.counters import Command

logger = logging.getLogger(__name__)

# OPEN's tasks that beat does not send. The processes that show or store
# the counts do not load every task, so they are listed here. A test
# compares them with the registered ones.
OTHER_TASKS: Final = (
    "apps.clubs.tasks.run_verification_checks",
    "apps.emails.tasks.send_queued_email",
    "apps.exports.tasks.build_data_export",
    "apps.matches.tasks.process_results_file",
    "apps.matches.tasks.run_bulk_void",
    "apps.matches.tasks.send_batch_notices",
    "apps.matches.tasks.send_bulk_void_notices",
    "apps.matches.tasks.send_release_notices",
    "apps.notifications.tasks.deliver_push",
    "apps.notifications.tasks.send_push",
    "apps.players.tasks.delete_removed_pictures",
    "apps.ratings.tasks.update_ratings_for_match",
    "apps.webhooks.tasks.deliver_event",
    "config.ping",
)
TASK_NAMES: Final = tuple(
    sorted(
        {str(entry["task"]) for entry in settings.CELERY_BEAT_SCHEDULE.values()}
        | set(OTHER_TASKS)
    )
)
OTHER: Final = "other"
LABELS: tuple[str, ...] = (*TASK_NAMES, OTHER)

# "<worker token>:<slot>" -> "<task>|<start in milliseconds>"
RUNNING: Final = "open-counters:running"
# "<worker token>" -> its last sign of life. This and every time below is
# in seconds.
WORKERS: Final = "open-counters:workers"
# "<beat entry>" -> the start of the latest run that beat sent
LAST_START: Final = "open-counters:last-start"
# "<task>" -> the start of the latest run that never finished
LAST_UNFINISHED: Final = "open-counters:last-unfinished"
STATE_SECONDS: Final = 7 * 24 * 60 * 60

FLUSH_SECONDS: Final = 30
# A worker without a sign of life for this long is gone: six missed ones.
GONE_AFTER: Final = 180
# Celery stops a run at its hard time limit. This much later it is lost.
LIMIT_MARGIN: Final = 120
FORGET_WORKER_AFTER: Final = 24 * 60 * 60

_time = time.time
_clock = time.monotonic


def _quietly[**P](count: Callable[P, None]) -> Callable[P, None]:
    """Counting must never change a task, so an error is only logged, by its
    class. Celery would log the error's text."""

    @wraps(count)
    def run(*args: P.args, **kwargs: P.kwargs) -> None:
        try:
            count(*args, **kwargs)
        except SoftTimeLimitExceeded:
            raise
        except Exception as exc:
            logger.warning("A task was not counted: %s", type(exc).__name__)

    return run


def _label(task_name: str) -> str:
    return task_name if task_name in LABELS else OTHER


def read_counts(starts: Iterable[float]) -> list[dict[str, int]]:
    """What each 5 minutes from ``starts`` counted, or an empty one for a
    window that nothing was counted in (OD23). Raises when Valkey fails."""
    windows = counters.read(
        [("HGETALL", counters.window_key("worker", at)) for at in starts]
    )
    return [{name: int(n) for name, n in window.items()} for window in windows]


# Runs that go on


@dataclass(frozen=True, slots=True)
class Entry:
    """A run that started and has not ended, as far as Valkey knows."""

    worker: str
    field: str
    label: str
    started: float


def _entry(field: str, value: str) -> Entry | None:
    task, _, started = value.rpartition("|")
    if not task or not started.isdecimal():
        return None
    worker, _, _ = field.partition(":")
    return Entry(worker, field, _label(task), int(started) / 1000)


def entries(running: Mapping[str, str]) -> list[Entry]:
    """The runs in ``RUNNING``, without any that cannot be read."""
    found = (_entry(field, value) for field, value in running.items())
    return [entry for entry in found if entry is not None]


def times(stored: Mapping[str, str]) -> dict[str, float]:
    """The times of one of the other hashes."""
    return {name: float(value) for name, value in stored.items()}


def is_lost(entry: Entry, workers: Mapping[str, float], now: float) -> bool:
    """Whether a run can no longer end: its worker is gone, or it is past
    its hard time limit. The worker's clean-up and the page both ask this."""
    limit = (
        settings.CELERY_TASK_TIME_LIMIT
        if entry.label == OTHER
        else scheduled_jobs.hard_limit(entry.label)
    )
    if now - entry.started > limit + LIMIT_MARGIN:
        return True
    # A new worker may run a task before its first sign of life.
    return now - workers.get(entry.worker, entry.started) > GONE_AFTER


def _unfinished(runs: Sequence[Entry]) -> list[Command]:
    window = counters.window_key("worker", _time())
    return [
        command
        for run in runs
        for command in (
            ("HINCRBY", window, f"unfinished:{run.label}", 1),
            ("EXPIRE", window, counters.KEEP_SECONDS),
            ("HSET", LAST_UNFINISHED, run.label, int(run.started)),
            ("EXPIRE", LAST_UNFINISHED, STATE_SECONDS),
        )
    ]


# A child process


@dataclass(slots=True)
class _Run:
    label: str
    began: float
    outcome: str = ""


@dataclass(slots=True)
class _Child:
    field: str
    # When this process took its slot. An older run there was another's.
    since: float
    run: _Run | None = None


@dataclass(slots=True)
class _Main:
    token: str
    concurrency: int = 0
    window: int = 0
    ticks: int = 0
    busy: int = 0
    flushed: float | None = None
    swept: int = 0


_child: _Child | None = None
_main: _Main | None = None


def forget() -> None:
    """Be neither kind of process again. For tests."""
    global _child, _main
    _child = _main = None


@_quietly
def child_started(slot: int | None = None) -> None:
    """This process is a child of the worker now, just after the fork."""
    global _child, _main
    # The token came with the fork, and names the worker, not this child.
    token = "unknown" if _main is None else _main.token
    _main = None
    if slot is None:
        # billiard sets it on each pool process. A solo worker has none.
        slot = getattr(current_process(), "index", 0)
    _child = _Child(field=f"{token}:{slot}", since=_time())


@_quietly
def run_started(task: Any) -> None:
    if _child is None or task.request.is_eager:
        return
    now = _time()
    label = _label(task.name)
    _child.run = _Run(label, _clock())
    window = counters.window_key("worker", now)
    commands: list[Command] = [
        ("HGET", RUNNING, _child.field),
        ("HSET", RUNNING, _child.field, f"{label}|{int(now * 1000)}"),
        ("HINCRBY", window, f"started:{label}", 1),
        ("EXPIRE", window, counters.KEEP_SECONDS),
    ]
    entry = scheduled_jobs.beat_entry_name(task.request)
    if entry is not None:
        commands += [
            ("HSET", LAST_START, entry, int(now)),
            ("EXPIRE", LAST_START, scheduled_jobs.STATE_SECONDS),
        ]
    replies = counters.write(commands)
    if not replies or replies[0] is None:
        return
    before = _entry(_child.field, replies[0])
    # This process has ended every run of its own, also one whose end it
    # could not write. So only an older one never finished.
    if before is not None and before.started < _child.since:
        counters.write(_unfinished([before]))


@_quietly
def run_outcome(request: Any, outcome: str) -> None:
    """Remember how the run ends. ``run_ended`` counts it."""
    if _child is None or _child.run is None or request.is_eager:
        return
    _child.run.outcome = outcome


@_quietly
def run_ended(task: Any, state: str | None) -> None:
    """Count the run. Celery gives no ``state`` when the process is about to
    exit: then the run stays, and the next child finds it."""
    if _child is None or _child.run is None or task.request.is_eager:
        return
    run, _child.run = _child.run, None
    if state is None:
        return
    commands: list[Command] = [("HDEL", RUNNING, _child.field)]
    # None for a run that ended without a result (Reject and Ignore).
    if run.outcome:
        window = counters.window_key("worker", _time())
        took = max(0, round((_clock() - run.began) * 1000))
        commands += [
            ("HINCRBY", window, f"{run.outcome}:{run.label}", 1),
            ("HINCRBY", window, f"ms:{run.label}", took),
            ("EXPIRE", window, counters.KEEP_SECONDS),
        ]
    counters.write(commands)


# The main process


@_quietly
def main_started() -> None:
    """This process is a worker's main process, before it makes children."""
    global _main
    # Random, so it tells nothing about the host or the process.
    _main = _Main(token=secrets.token_hex(8))


@_quietly
def main_ready(concurrency: int) -> None:
    if _main is not None:
        _main.concurrency = concurrency


@_quietly
def main_tick() -> None:
    """Celery's heart calls this every 2 seconds."""
    if _main is None or not _main.concurrency:
        return
    now = _time()
    window = counters.window_start(now)
    due = _main.flushed is None or _clock() - _main.flushed >= FLUSH_SECONDS
    if _main.ticks and (due or window != _main.window):
        _flush(_main, now)
    _main.window = window
    _main.ticks += _main.concurrency
    _main.busy += min(len(worker_state.active_requests), _main.concurrency)
    if _main.flushed is None:
        _flush(_main, now)


@_quietly
def main_stopped() -> None:
    """The worker stops as it should. It leaves no token, so nobody waits
    for its next sign of life."""
    global _main
    if _main is None:
        return
    main, _main = _main, None
    counters.write(
        [*_marks(main), ("HDEL", WORKERS, main.token)],
        helper=False,
    )


def _marks(main: _Main) -> list[Command]:
    if not main.ticks:
        return []
    window = counters.window_key("worker", main.window)
    return [
        ("HINCRBY", window, "ticks", main.ticks),
        ("HINCRBY", window, "busy", main.busy),
        ("EXPIRE", window, counters.KEEP_SECONDS),
    ]


def _flush(main: _Main, now: float) -> None:
    commands = [
        *_marks(main),
        ("HSET", WORKERS, main.token, int(now)),
        ("EXPIRE", WORKERS, STATE_SECONDS),
        ("EXPIRE", RUNNING, STATE_SECONDS),
    ]
    # Also when the write fails: a window that could not be counted must
    # not look like a quiet one later (OD23).
    main.ticks = main.busy = 0
    main.flushed = _clock()
    if counters.write(commands, helper=False) is None:
        return
    window = counters.window_start(now)
    if main.swept != window:
        main.swept = window
        _sweep(now)


def _sweep(now: float) -> None:
    """Count the runs that no child will find, and forget old workers."""
    replies = counters.write([("HGETALL", RUNNING), ("HGETALL", WORKERS)], helper=False)
    if replies is None:
        return
    running, workers = replies[0], times(replies[1])
    lost = [entry for entry in entries(running) if is_lost(entry, workers, now)]
    commands: list[Command] = [
        ("HDEL", WORKERS, token)
        for token, seen in workers.items()
        if now - seen > FORGET_WORKER_AFTER
    ]
    # Asked again as it goes: only one worker gets it, and a child that has
    # just started its next run in this slot counts the lost one itself.
    taken = len(commands)
    for entry in lost:
        commands += [("HGET", RUNNING, entry.field), ("HDEL", RUNNING, entry.field)]
    if not commands:
        return
    replies = counters.write(commands, helper=False)
    if replies is None:
        return
    mine = [
        entry
        for entry, value in zip(lost, replies[taken::2], strict=True)
        if value == running[entry.field]
    ]
    if mine:
        counters.write(_unfinished(mine), helper=False)
