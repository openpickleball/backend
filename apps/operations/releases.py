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
# A fixed Postgres advisory lock key (signed 64 bits), so that processes that
# start together store one marker. From a digest, like the lock of the
# community release, so it shares no value with another lock.
_LOCK_KEY: Final = int.from_bytes(
    hashlib.sha256(b"open:operations:release-marker").digest()[:8],
    "big",
    signed=True,
)

# Replaced in tests.
_monotonic = time.monotonic

# What this process has reported, and when it may try again after a failure.
_reported: set[str] = set()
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

    Cheap to call often: a process that has succeeded does nothing more, and
    one that failed waits ``RETRY_SECONDS``. It never raises, except when the
    time limit of the task around it has passed.
    """
    value = running_release()
    if value is None or kind in _reported:
        return
    if _monotonic() < _not_before.get(kind, float("-inf")):
        return
    try:
        # Not at the top: it loads the match admin and the engine.
        from config.operations import db_check

        db_check(partial(_store_change, kind, value))()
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
    _reported.add(kind)


def _store_change(kind: str, value: str) -> None:
    """Call it in a transaction, which holds the lock until it ends."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s)", [_LOCK_KEY])
    newest = (
        ReleaseMarker.objects.filter(kind=kind)
        .order_by("-at")
        .values_list("value", flat=True)
        .first()
    )
    if newest != value:
        ReleaseMarker.objects.create(kind=kind, value=value, at=timezone.now())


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
