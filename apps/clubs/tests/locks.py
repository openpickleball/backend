"""Waiting for a lock on purpose, for tests on several connections."""

import time

from django.db import connection

WAIT_SECONDS = 30


def wait_until_blocked_by_this_connection() -> None:
    """Return once another connection waits for a lock this one holds.

    Reads ``pg_locks``, since ``pg_stat_activity`` keeps its first answer
    until the transaction ends."""
    deadline = time.monotonic() + WAIT_SECONDS
    while time.monotonic() < deadline:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT count(*) FROM pg_locks "
                "WHERE NOT granted AND pg_backend_pid() = ANY(pg_blocking_pids(pid))"
            )
            [waiting] = cursor.fetchone()
        if waiting:
            return
        time.sleep(0.02)
    raise AssertionError("The second change never waited for the first.")
