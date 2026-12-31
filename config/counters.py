"""Counters in Valkey that never hold up the work they count (#807, ADR 0165).

A process adds to a hash for each 5 minutes, and a collector of the
Operations dashboard reads it afterwards (OD18, OD23). This module knows how
to write and read, not what is counted: ``config/task_counters.py`` counts
the background tasks, ``config/service_calls.py`` the calls to outside
services, ``config/security_counts.py`` what OPEN refused, with one hash for
each hour, ``config/request_counters.py`` the requests,
``config/delivery_counts.py`` what became of emails and pushes, and
``apps/emails/provider_limits.py`` the emails of a month (#955), with one hash
for each month and one for each day.

What a caller of ``write()`` can rely on:

- It never raises an error of its own, whatever Valkey does. An exception
  that a signal raises in the caller, such as Celery's soft time limit,
  passes through.
- Its own write takes at most ``WAIT_SECONDS``, the connection included. Socket
  timeouts alone cannot promise that, because each part of a slow answer
  starts them again. So the commands run on a helper thread, and the caller
  stops waiting for it. With ``helper=False`` there is no such thread, and
  the limit is for each step on the socket, not for all of them together.
- After a failure this process counts nothing for ``PAUSE_SECONDS``, and
  logs one warning with the exception's class. A write that took longer than
  ``SLOW_SECONDS`` counts, and then starts the same pause. Otherwise a slow
  Valkey would delay every task a little.

The web writes too: gunicorn does not load the app before it forks, so
the helper thread starts in each web worker, never in the process that forks.
``docs/operations-dashboard.md`` has what a write costs there.

A count may be lost, or counted twice when Valkey did the work and its
answer was lost. Both are accepted (OD23).

Writes of one process run one after the other, so a caller may first wait for
the write of another thread. That one takes under ``SLOW_SECONDS``, or else it
starts the pause and the caller does not write. So the whole wait is at most
about ``WAIT_SECONDS`` and ``SLOW_SECONDS`` together. Two kinds of process
have two threads that write. In a web process, the watcher of
``config/request_counters.py`` writes beside the thread of the requests, which
writes the calls to outside services during a request and the refusals after
its answer. In the worker's
main process, Celery fires its timers on a thread of their own as it stops,
and one of them can report a hard time limit.
"""

import logging
import os
import queue
import ssl
import threading
import time
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any, Final, Literal
from urllib.parse import urlsplit

import redis
from django.conf import settings
from sentry_sdk.scope import Scope, ScopeType, use_isolation_scope, use_scope

from config.valkey_transport import connection_retry

logger = logging.getLogger(__name__)

type Command = tuple[str | int, ...]

WINDOW_SECONDS: Final = 5 * 60
KEEP_SECONDS: Final = 6 * 60 * 60
WAIT_SECONDS: Final = 0.25
SLOW_SECONDS: Final = 0.1
PAUSE_SECONDS: Final = 30
# For the page and the collectors, as ``BROKER_TIMEOUT_SECONDS``.
READ_SECONDS: Final = 2.0
HELPER: Final = "open-counters"

_clock = time.monotonic


def window_start(at: float) -> int:
    """The start of the 5 minutes that hold ``at``, in epoch seconds."""
    return int(at // WINDOW_SECONDS * WINDOW_SECONDS)


def window_key(
    kind: Literal["worker", "services", "web", "delivery"], at: float
) -> str:
    """The key of one kind of counts for the 5 minutes that hold ``at``."""
    return f"open-counters:{kind}:{window_start(at)}"


def _connect(seconds: float) -> redis.Redis:
    """A client that opens its connection with its first command.

    ``protocol`` 2 and no ``driver_info`` keep the opening short: nothing
    is asked but the password and the database.
    """
    return redis.Redis.from_url(
        settings.REDIS_URL,
        protocol=2,
        driver_info=None,
        decode_responses=True,
        socket_timeout=seconds,
        socket_connect_timeout=seconds,
        retry=connection_retry(),
    )


def _run(client: redis.Redis, commands: Sequence[Command], *, atomic: bool) -> Any:
    # redis-py has no type for execute_command.
    pipeline: Any = client.pipeline(transaction=atomic)
    for command in commands:
        pipeline.execute_command(*command)
    return pipeline.execute()


class _Job:
    """One write on its way through the helper thread."""

    def __init__(self, commands: Sequence[Command]) -> None:
        self.commands = commands
        self.done = threading.Event()
        self.replies: list[Any] | None = None
        self.error = ""


def _help(jobs: "queue.SimpleQueue[_Job | None]") -> None:
    """The helper thread. It writes to its job only, so an answer that comes
    too late changes nothing.

    sentry-sdk gives a new thread the scopes of the one that starts it, here
    those of one task. With new ones, no write joins that task's trace.
    """
    client: redis.Redis | None = None
    with (
        use_isolation_scope(Scope(ty=ScopeType.ISOLATION)),
        use_scope(Scope(ty=ScopeType.CURRENT)),
    ):
        while (job := jobs.get()) is not None:
            try:
                client = client or _connect(WAIT_SECONDS)
                job.replies = _run(client, job.commands, atomic=True)
            except Exception as exc:  # Counting must never change the work.
                job.error = type(exc).__name__
            job.done.set()
    if client is not None:
        client.close()


class _Writer:
    """What one process holds. A forked process makes its own."""

    def __init__(self) -> None:
        self.pid = os.getpid()
        # A thread waits for the one that writes. A signal handler may write
        # in the middle of a write of its own thread.
        self.lock = threading.RLock()
        self.paused_until = 0.0
        self.client: redis.Redis | None = None
        self.jobs: queue.SimpleQueue[_Job | None] = queue.SimpleQueue()
        self.thread: threading.Thread | None = None
        # The queue that the helper thread reads.
        self.helped: queue.SimpleQueue[_Job | None] | None = None

    def give_up(self, error: str) -> None:
        """Pause, and start again later with a new connection."""
        self.paused_until = _clock() + PAUSE_SECONDS
        self.drop()
        logger.warning(
            "The counters were not written: %s. This process counts nothing "
            "for %d seconds.",
            error,
            PAUSE_SECONDS,
        )

    def judge(self, began: float) -> None:
        """Pause after a write that worked but was slow. The connection
        stays: opening it may have been the slow part."""
        if time.monotonic() - began <= SLOW_SECONDS:
            return
        self.paused_until = _clock() + PAUSE_SECONDS
        logger.warning(
            "The counters were slow: a write took more than %s seconds. This "
            "process counts nothing for %d seconds.",
            SLOW_SECONDS,
            PAUSE_SECONDS,
        )

    def drop(self) -> None:
        self.client = None
        # The helper ends after the job it is at. ``thread`` stays, so no
        # second one starts while this one is stuck.
        self.jobs.put(None)
        self.jobs = queue.SimpleQueue()

    def write_here(self, commands: Sequence[Command]) -> list[Any] | None:
        began = time.monotonic()
        try:
            self.client = self.client or _connect(WAIT_SECONDS)
            replies: list[Any] = _run(self.client, commands, atomic=True)
        except Exception as exc:  # Counting must never change the work.
            self.give_up(type(exc).__name__)
            return None
        self.judge(began)
        return replies

    def write_with_helper(self, commands: Sequence[Command]) -> list[Any] | None:
        began = time.monotonic()
        # Another queue: the helper was told to end, or there is none yet.
        if self.helped is not self.jobs:
            if self.thread is not None and self.thread.is_alive():
                self.give_up("the last write has not ended")
                return None
            thread = threading.Thread(
                target=_help, args=[self.jobs], name=HELPER, daemon=True
            )
            try:
                thread.start()
            except RuntimeError as exc:  # No thread is left to start.
                self.give_up(type(exc).__name__)
                return None
            self.thread, self.helped = thread, self.jobs
        job = _Job(commands)
        self.jobs.put(job)
        if not job.done.wait(max(0.0, began + WAIT_SECONDS - time.monotonic())):
            self.give_up("TimeoutError")
            return None
        if job.error:
            self.give_up(job.error)
        else:
            self.judge(began)
        return job.replies


_writer: _Writer | None = None
_reader: tuple[int, redis.Redis] | None = None


def forget() -> None:
    """Drop the connections and the pause of this process. For tests."""
    global _writer, _reader
    if _writer is not None:
        _writer.drop()
    _writer = _reader = None


def write(
    commands: Sequence[Command], *, helper: bool = True, completes: bool = False
) -> list[Any] | None:
    """Run ``commands`` in one transaction, and return their replies.

    None means that nothing is known: this process is paused, or Valkey
    failed or did not answer in time. The commands may still have run.

    ``helper`` False starts no thread, for the worker's main process: it
    forks children, and a fork beside a second thread can hang the child.
    There the socket timeouts bound each step of the wait, not all of it.

    ``completes`` is for the rest of a write that worked. It ignores the
    pause, which that write may have started by being slow. Never use it in a
    process that runs tasks, because it adds to their wait.
    """
    global _writer
    if _writer is None or _writer.pid != os.getpid():
        _writer = _Writer()
    writer = _writer
    with writer.lock:
        if _clock() < writer.paused_until and not completes:
            return None
        if helper:
            return writer.write_with_helper(commands)
        return writer.write_here(commands)


def certificate_end() -> datetime | None:
    """When the certificate of Valkey ends, from a connection of OPEN's own
    (#816). None without TLS. Raises when it cannot be read.

    For a page or a collector, never in a request that a player waits for.
    """
    if urlsplit(settings.REDIS_URL).scheme != "rediss":
        return None
    # redis-py has no public way to the certificate.
    connection: Any = _connect(READ_SECONDS).connection_pool.get_connection()
    try:
        ends = connection._sock.getpeercert()["notAfter"]
    finally:
        connection.disconnect()
    return datetime.fromtimestamp(ssl.cert_time_to_seconds(ends), UTC)


def read(commands: Sequence[Command]) -> list[Any]:
    """The replies to commands that only read, for a page or a collector.

    It raises when Valkey fails, waits longer than a write, and does not
    look at the pause. Threads may share it.
    """
    global _reader
    pid = os.getpid()
    if _reader is None or _reader[0] != pid:
        _reader = (pid, _connect(READ_SECONDS))
    replies: list[Any] = _run(_reader[1], commands, atomic=False)
    return replies
