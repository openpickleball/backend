"""Liveness and readiness checks, mounted at /api/v1/health/.

`live` answers as long as the process serves requests. It touches no
database and no cache, so a dependency outage never restarts the app.

`ready` checks the default database and the default cache. It answers 200
when both work and 503 when either fails, so a load balancer stops sending
traffic until the app can serve it. When both work, the process also
compares the release it runs with the last one stored, and stores a change
(#817, ADR 0165), at most every 4 minutes. That never raises and never
changes the answer. It can delay it on a slow database: each of its queries
has half a second, it waits for no lock of another report, and after a
failure it waits 30 seconds. No timeout here bounds its wait in the pool's
queue, or on a server that goes silent, as for the check below.

The database query runs in its own transaction under `SET LOCAL
statement_timeout` (ADR 0088). `SET LOCAL` lasts only until that
transaction ends, so it holds behind a pool in transaction mode (ADR 0038)
and never leaks to the next request. Postgres enforces the bound, so it
covers a slow query on a live server. The connect timeout bounds
connects, and the pool's `query_wait_timeout` bounds a wait in its queue
for a server connection. Nothing here bounds a server that goes silent
while the check holds a server connection: gunicorn's worker timeout ends
that request.

Whatever the result, `ready` also notes that the web counts what it refuses
(`config/security_counts.py`, #816). That is written after the answer.

Neither takes auth. A response says only whether the app is ready. It
never names a check, so the public URL does not show which services OPEN
depends on (#604, ADR 0112). The log names the check that failed and the
exception class only, never its text: driver errors name hosts and ports.
Both responses carry `Cache-Control: no-store`, so no proxy serves a stale
result.
"""

import logging
from collections.abc import Callable
from typing import Literal
from uuid import uuid4

from django.core.cache import cache
from django.db import DEFAULT_DB_ALIAS, connections, transaction
from django.db import Error as DatabaseError
from django.http import HttpRequest
from django.views.decorators.cache import never_cache
from ninja import Router, Schema, Status
from ninja.decorators import decorate_view

from apps.operations.models import ReleaseKind
from apps.operations.releases import report_release
from config import security_counts

logger = logging.getLogger(__name__)

router = Router(tags=["health"])

CheckStatus = Literal["ok", "fail"]

# The bound on the readiness database query, the same as the Operations
# page's database checks (ADR 0066). It bounds the database check's part
# only: connect plus this stays under the probe's timeout, but the cache
# check runs after with its own 2 second timeouts, so a slow database and a
# slow cache together can still outlast the probe. After both checks, the
# report of the running release has its own, shorter limit for each query
# (``QUERY_TIMEOUT_MS`` in apps/operations/releases.py). No timeout bounds a
# wait in the pool's queue, for the check or for the report (ADR 0088).
READY_DATABASE_TIMEOUT_MS = 2000

_READY_QUERY = "SELECT 1"


class LiveOut(Schema):
    status: Literal["ok"]


class ReadyOut(Schema):
    status: Literal["ok", "unavailable"]


def _check_database() -> bool:
    with (
        transaction.atomic(using=DEFAULT_DB_ALIAS),
        connections[DEFAULT_DB_ALIAS].cursor() as cursor,
    ):
        cursor.execute(
            f"SET LOCAL statement_timeout = {int(READY_DATABASE_TIMEOUT_MS)}"
        )
        cursor.execute(_READY_QUERY)
        row = cursor.fetchone()
    return bool(row == (1,))


def _check_cache() -> bool:
    # A unique key per probe, so two probes never read each other's value.
    # The short timeout bounds a leftover key if the delete fails.
    key = f"health:ready:{uuid4().hex}"
    value = uuid4().hex
    cache.set(key, value, timeout=10)
    ok: bool = cache.get(key) == value
    cache.delete(key)
    return ok


def _error_class(exc: Exception) -> str:
    """The exception's class name, never its text.

    Django wraps a driver error in its own class (a cancelled query becomes
    `OperationalError`), so for a database error name the driver's class,
    such as `QueryCanceled`, which says what went wrong.
    """
    if isinstance(exc, DatabaseError) and exc.__cause__ is not None:
        return type(exc.__cause__).__name__
    return type(exc).__name__


def _run(name: str, check: Callable[[], bool]) -> CheckStatus:
    """Run one check. Any failure means "fail", never a 500."""
    try:
        passed = check()
    except Exception as exc:  # Any failure means not ready.
        logger.warning("Readiness check %s failed: %s", name, _error_class(exc))
        return "fail"
    if not passed:
        logger.warning("Readiness check %s failed: unexpected result", name)
        return "fail"
    return "ok"


@router.get("/live", response=LiveOut, operation_id="health_live")
@decorate_view(never_cache)
def live(request: HttpRequest) -> dict[str, str]:
    return {"status": "ok"}


@router.get(
    "/ready",
    response={200: ReadyOut, 503: ReadyOut},
    operation_id="health_ready",
)
@decorate_view(never_cache)
def ready(request: HttpRequest) -> Status[ReadyOut]:
    # Run both, so a second failure still reaches the log.
    database = _run("database", _check_database)
    cache_status = _run("cache", _check_cache)
    is_ready = database == "ok" and cache_status == "ok"
    if is_ready:
        report_release(ReleaseKind.WEB)
    # Written after the answer, so it cannot change or delay it (#816).
    security_counts.mark()
    if is_ready:
        return Status(200, ReadyOut(status="ok"))
    return Status(503, ReadyOut(status="unavailable"))
