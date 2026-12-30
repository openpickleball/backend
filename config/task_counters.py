"""What the worker counts about its tasks (#807, ADR 0165, OD18 and OD23).

The signal receivers in ``config/celery.py`` call this module, in two kinds
of process:

- **A child process** runs the tasks. It counts each start, each outcome,
  and the run time, by the task's name, in the hash of the current 5
  minutes. While a run goes on, one field in ``RUNNING`` names the task and
  its start. The field belongs to the child's slot. A replacement child
  takes the slot over, and empties it first.
- **The main process** starts the children and never runs a task. It goes
  on while a long task holds a child, so it marks each 5 minutes as counted
  (``ticks``), measures how many children are busy, and tells that the
  worker is alive (``WORKERS``). It counts the runs that never finish:
  Celery tells it when one of its own is stopped at the hard time limit or
  loses its process, and it finds the runs of other workers that are gone.

A live rating update that changed the ratings also counts how long its match
waited (#812). The process that queues it puts the time in the message, which
is when the match began to count, and the child process counts the wait in a
fixed range, in the same write that ends the run.

A run that never finishes counts as "unfinished" and not as failed. A field
in ``RUNNING`` alone never proves one, because the end of a run may not have
been written (see ``config/counters.py``). A message that expired before it
ran counts as nothing: it is no failure.

Everything stored is a task's or entry's name from code, a number, a time,
or a random token that stands for one start of a worker. Never an argument,
a result, a task id, an error's text, or a host name (OD3). A name that is
not in ``LABELS`` counts as ``other`` (OD2).
"""

import logging
import math
import secrets
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from enum import Enum
from functools import wraps
from typing import Any, Final

from billiard.process import current_process
from celery.exceptions import (
    SoftTimeLimitExceeded,
    TimeLimitExceeded,
    WorkerLostError,
)
from celery.worker import state as worker_state
from django.conf import settings

from config import counters, response_times, scheduled_jobs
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

# The live rating update, and the result of a run that changed the ratings.
UPDATE_RATINGS: Final = "apps.ratings.tasks.update_ratings_for_match"
UPDATED: Final = "updated"
# The header of its message that says when it was queued.
QUEUED_AT: Final = "open_queued_at"
# The ranges of a wait, in milliseconds: from 5 seconds to 6 hours. The labels
# are stored, so other ranges need a new metric.
WAIT_BOUNDS: Final = tuple(
    1000 * seconds for seconds in (5, 15, 30, 60, 120, 300, 600, 1800, 3600, 21_600)
)
WAIT_LABELS: Final = response_times.labels(WAIT_BOUNDS)

# "<worker token>:<slot>" -> "<task>|<start in milliseconds>"
RUNNING: Final = "open-counters:running"
# "<worker token>" -> its last sign of life. This and every time below is
# in seconds.
WORKERS: Final = "open-counters:workers"
# "<beat entry>" -> the start of the latest run that beat sent
LAST_START: Final = "open-counters:last-start"
# "<task>" -> when its latest run that never finished was lost, as far as
# known
LAST_UNFINISHED: Final = "open-counters:last-unfinished"
STATE_SECONDS: Final = 7 * 24 * 60 * 60

FLUSH_SECONDS: Final = 30
# A worker without a sign of life for this long is gone: six missed ones.
GONE_AFTER: Final = 180
# Celery stops a run at its hard time limit. This much later it has ended,
# also when nothing was written about it.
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


# When a match began to count


@_quietly
def mark_queued(headers: Any) -> None:
    """Put the time in a message that is about to be queued. It runs in every
    process that queues a live update, and must never stop one."""
    if headers is not None:
        headers[QUEUED_AT] = _time()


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


class EntryState(Enum):
    RUNNING = "running"
    # Its worker is gone, and took the run with it.
    LOST = "lost"
    # The run ended, and its end could not be written.
    LEFT_BEHIND = "left behind"


def _is_gone(entry: Entry, workers: Mapping[str, float], now: float) -> bool:
    # A new worker may run a task before its first sign of life.
    return now - workers.get(entry.worker, entry.started) > GONE_AFTER


def entry_state(entry: Entry, workers: Mapping[str, float], now: float) -> EntryState:
    """What an entry says. The worker's clean-up and the page both ask this."""
    gone = _is_gone(entry, workers, now)
    limit = (
        settings.CELERY_TASK_TIME_LIMIT
        if entry.label == OTHER
        else scheduled_jobs.hard_limit(entry.label)
    )
    # The last time that the worker is known to have lived.
    alive = workers.get(entry.worker, entry.started) if gone else now
    if alive - entry.started > limit + LIMIT_MARGIN:
        return EntryState.LEFT_BEHIND
    return EntryState.LOST if gone else EntryState.RUNNING


def _unfinished(label: str, lost: float) -> list[Command]:
    window = counters.window_key("worker", _time())
    return [
        ("HINCRBY", window, f"unfinished:{label}", 1),
        ("EXPIRE", window, counters.KEEP_SECONDS),
        ("HSET", LAST_UNFINISHED, label, int(lost)),
        ("EXPIRE", LAST_UNFINISHED, STATE_SECONDS),
    ]


# A child process


@dataclass(slots=True)
class _Run:
    label: str
    began: float
    outcome: str = ""
    # The range of the wait before a live rating update.
    wait: str = ""


@dataclass(slots=True)
class _Child:
    field: str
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
    # Since when every write of this process has worked.
    working_since: float | None = None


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
    _child = _Child(field=f"{token}:{slot}")
    # The process that had this slot is gone, and so is its run.
    counters.write([("HDEL", RUNNING, _child.field)])


@_quietly
def run_started(task: Any) -> None:
    if _child is None or task.request.is_eager:
        return
    now = _time()
    label = _label(task.name)
    _child.run = _Run(label, _clock())
    window = counters.window_key("worker", now)
    commands: list[Command] = [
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
    counters.write(commands)


@_quietly
def run_outcome(request: Any, outcome: str) -> None:
    """Remember how the run ends. ``run_ended`` counts it."""
    if _child is None or _child.run is None or request.is_eager:
        return
    _child.run.outcome = outcome


@_quietly
def rating_updated(task: Any, result: object) -> None:
    """Remember how long the match waited, when the run changed the ratings.
    ``run_ended`` counts it. Only the range is kept, never the result."""
    if _child is None or _child.run is None or task.request.is_eager:
        return
    if task.name != UPDATE_RATINGS or result != UPDATED:
        return
    # A message of the release before has none.
    queued = getattr(task.request, QUEUED_AT, None)
    if not isinstance(queued, int | float) or not math.isfinite(queued):
        return
    # The clocks of two machines differ a little.
    waited = max(0.0, _time() - queued)
    _child.run.wait = response_times.label_for(waited, WAIT_BOUNDS)


@_quietly
def run_ended(task: Any, state: str | None) -> None:
    """Count the run. Celery gives no ``state`` when the process is about to
    exit: then the run is lost, and the main process counts it."""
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
            *([("HINCRBY", window, f"rating_wait:{run.wait}", 1)] if run.wait else []),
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
def run_lost(task: Any, task_id: str | None, error: object) -> None:
    """Count a run of this worker that Celery stopped at its hard time limit,
    or that lost its process.

    For a hard time limit Celery sends the signal twice, and only one of the
    two has the run's request. So the run counts once.
    """
    if _main is None or not isinstance(error, TimeLimitExceeded | WorkerLostError):
        return
    if task_id is None or task.request.id != task_id:
        return
    _write_from(_main, _unfinished(_label(task.name), _time()))


@_quietly
def main_stopped() -> None:
    """The worker stops as it should. It leaves no token, so nobody waits
    for its next sign of life."""
    global _main
    if _main is None:
        return
    main, _main = _main, None
    commands = [*_marks(main), ("HDEL", WORKERS, main.token)]
    # After a cold stop Celery forgets the runs that it cut off, so none is
    # active then either. Those stay, for another worker to count.
    if not worker_state.active_requests and not worker_state.should_terminate:
        commands += [
            ("HDEL", RUNNING, f"{main.token}:{slot}")
            for slot in range(main.concurrency)
        ]
    counters.write(commands, helper=False)


def _write_from(
    main: _Main, commands: list[Command], *, completes: bool = False
) -> list[Any] | None:
    replies = counters.write(commands, helper=False, completes=completes)
    if replies is None:
        main.working_since = None
    elif main.working_since is None:
        main.working_since = _clock()
    return replies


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
    if _write_from(main, commands) is None or main.working_since is None:
        return
    window = counters.window_start(now)
    # After a failure of Valkey no worker could say that it lives. Give the
    # others as long as it takes to look gone.
    waited = _clock() - main.working_since >= GONE_AFTER
    if waited and main.swept != window and _sweep(main, now):
        main.swept = window


def _sweep(main: _Main, now: float) -> bool:
    """Count the runs of workers that are gone, and forget old workers.

    An entry of a worker that lives stays, whatever its age. Its child may
    start the next run in that slot at any moment. False means that it could
    not look, so it is worth another try.
    """
    replies = _write_from(main, [("HGETALL", RUNNING), ("HGETALL", WORKERS)])
    if replies is None:
        return False
    workers = times(replies[1])
    gone = [entry for entry in entries(replies[0]) if _is_gone(entry, workers, now)]
    old = [token for token, seen in workers.items() if now - seen > FORGET_WORKER_AFTER]
    commands: list[Command] = [("HDEL", RUNNING, entry.field) for entry in gone]
    commands += [("HDEL", WORKERS, token) for token in old]
    if not commands:
        return True
    replies = _write_from(main, commands, completes=True)
    if replies is None:
        return False
    # Another worker may look at the same time. Only one of them removes it.
    lost = [
        command
        for entry, removed in zip(gone, replies, strict=False)
        if removed and entry_state(entry, workers, now) is EntryState.LOST
        for command in _unfinished(
            entry.label, workers.get(entry.worker, entry.started)
        )
    ]
    if lost:
        # What was removed is found by nobody else.
        _write_from(main, lost, completes=True)
    return True
