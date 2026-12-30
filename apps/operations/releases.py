"""Which release runs, and when it changed (#817, ADR 0165: OD12, OD13).

The web and the worker each report the commit they were built from, which
``SENTRY_RELEASE`` holds. ``report_release`` stores a marker when that is
another one than before, and ``release_markers`` gives the markers to any
chart. ``apps.operations.release_tab`` shows the rest.
"""

import hashlib
import logging
import time
from datetime import datetime, timedelta
from functools import partial
from typing import TYPE_CHECKING, Final

from celery.exceptions import SoftTimeLimitExceeded
from django.conf import settings
from django.db import connection
from django.db.models import Exists, OuterRef
from django.utils import timezone

from apps.charts.components import Marker
from apps.operations.models import ReleaseKind, ReleaseMarker, is_release
from apps.operations.services import DAILY_SAMPLE_DAYS

if TYPE_CHECKING:
    from apps.operations.dashboard import View

logger = logging.getLogger(__name__)

# How long a process waits after a failed report before it tries again.
RETRY_SECONDS: Final = 30
# How long after a comparison a process compares again. Under the 5 minutes
# between two samples, so the worker compares each time.
COMPARE_SECONDS: Final = 4 * 60
# How old another release's marker is before a process that has compared once
# takes it for left behind. During a deploy old and new processes run side by
# side for some minutes, and must not take turns.
LEFT_BEHIND_AFTER: Final = timedelta(minutes=15)
# The limit of each query here. A readiness check may wait for the answer.
QUERY_TIMEOUT_MS: Final = 500
# Replaced in tests.
_monotonic = time.monotonic

# When this process last compared its release, and when it may try again after
# a try that came to nothing.
_compared: dict[str, float] = {}
_not_before: dict[str, float] = {}


def running_release() -> str | None:
    """The commit or version this process runs, or None when it is not known.

    A value of another shape is never shown or stored (OD12).
    """
    value: str | None = settings.SENTRY_RELEASE
    return value if value and is_release(value) else None


def is_commit(release: str) -> bool:
    return "." not in release


def short(release: str) -> str:
    """The first 7 characters of a commit, or the whole version."""
    return release[:7] if is_commit(release) else release


# Storing a change


def report_release(kind: ReleaseKind) -> None:
    """Store a marker if this process runs another release than the last one.

    The first comparison of a process stores a change at once. It compares
    again every ``COMPARE_SECONDS``, and then replaces only a marker that is
    ``LEFT_BEHIND_AFTER`` old, such as that of a deploy that was abandoned.

    Cheap to call often. A try that failed, or that found another process
    storing, waits ``RETRY_SECONDS`` and is no comparison. It never raises,
    except when the time limit of the task around it has passed.
    """
    value = running_release()
    now = _monotonic()
    if value is None or now < _not_before.get(kind, now):
        return
    compared = _compared.get(kind)
    if compared is not None and now - compared < COMPARE_SECONDS:
        return
    try:
        # Not at the top: it loads the match admin and the engine.
        from config.operations import db_check

        done = db_check(partial(_store_change, kind, value, first=compared is None))()
    except SoftTimeLimitExceeded:
        # An Exception subclass. Caught below, the task would run on into
        # its hard limit, which kills the worker process.
        raise
    except Exception as exc:  # A report never breaks the work around it.
        _not_before[kind] = _monotonic() + RETRY_SECONDS
        logger.warning(
            "The release of the %s was not stored: %s", kind, type(exc).__name__
        )
        return
    if done:
        _compared[kind] = _monotonic()
    else:
        _not_before[kind] = _monotonic() + RETRY_SECONDS


def _store_change(kind: ReleaseKind, value: str, *, first: bool) -> bool:
    """Compare, and store a change. False when another process is storing.

    Call it in a transaction, which holds the lock until it ends. It never
    waits for the lock.
    """
    with connection.cursor() as cursor:
        cursor.execute(f"SET LOCAL statement_timeout = {int(QUERY_TIMEOUT_MS)}")
    # Most times nothing has changed, and nobody needs the lock.
    if not _is_change(kind, value, first=first):
        return True
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_try_advisory_xact_lock(%s)", [_lock_key(kind)])
        [locked] = cursor.fetchone() or [False]
    if not locked:
        return False
    # Again: another process may have stored one since.
    if _is_change(kind, value, first=first):
        ReleaseMarker.objects.create(kind=kind, value=value, at=timezone.now())
    return True


def _lock_key(kind: ReleaseKind) -> int:
    """A fixed Postgres advisory lock key (signed 64 bits) for each kind, so
    that processes that start together store one marker. From a digest, like
    the lock of the community release, so it shares no value with another."""
    name = f"open:operations:release-marker:{kind}"
    digest = hashlib.sha256(name.encode()).digest()
    return int.from_bytes(digest[:8], "big", signed=True)


def _is_change(kind: ReleaseKind, value: str, *, first: bool) -> bool:
    newest = newest_marker(kind)
    if newest is None:
        return True
    if newest.value == value:
        return False
    return first or timezone.now() - newest.at >= LEFT_BEHIND_AFTER


def delete_old_markers(now: datetime) -> None:
    """Delete what is past its limit (OD13), but never the newest marker of a
    kind: the next report compares with it."""
    newer = ReleaseMarker.objects.filter(kind=OuterRef("kind"), at__gt=OuterRef("at"))
    ReleaseMarker.objects.filter(
        Exists(newer), at__lt=now - timedelta(days=DAILY_SAMPLE_DAYS)
    ).delete()


def newest_marker(kind: ReleaseKind, value: str | None = None) -> ReleaseMarker | None:
    """The newest marker of a kind, or of one release of it."""
    markers = ReleaseMarker.objects.filter(kind=kind)
    if value is not None:
        markers = markers.filter(value=value)
    return markers.order_by("-at").first()


# Releases on a chart


def release_markers(since: datetime) -> tuple[Marker, ...]:
    """The releases from ``since`` on, for the ``markers`` of any chart.

    Only those of the web. One deploy moves the worker too, and two lines
    for it would lie on each other.
    """
    rows = ReleaseMarker.objects.filter(kind=ReleaseKind.WEB, at__gte=since)
    return tuple(
        Marker(at, f"Release {short(value)}")
        for at, value in rows.order_by("at").values_list("at", "value")
    )


# The longest step of a chart. One in a shorter range begins before it.
_LONGEST_STEP: Final = timedelta(days=7)


def page_markers(view: "View") -> tuple[Marker, ...]:
    """The releases for every chart of one page, read once. Empty when they
    cannot be read, so the charts still draw. A chart leaves out those from
    before its first step."""
    since = view.now - view.time_range.length - _LONGEST_STEP
    return view.check("release_history", lambda: release_markers(since)).value or ()
