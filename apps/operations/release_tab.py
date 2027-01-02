"""The parts of the Release tab (#817, ADR 0165).

What runs, the versions, and which settings are on. A setting shows only as
on or off, or as set or not set, and only when it is in ``SWITCHES`` or
``SERVICES``. Its value is never read into the page.
"""

import platform
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final

import celery
import django
from django.conf import settings
from django.core.cache import cache
from django.db import connection

from apps.charts.components import UNAVAILABLE
from apps.operations.dashboard import Unavailable, View, kept_check, time_text
from apps.operations.models import ReleaseKind
from apps.operations.releases import is_commit, newest_marker, running_release
from apps.ratings.engine_adapter import engine_version, live_config
from config import operations
from config.status_page_alert import LAST_CHECK_CACHE_KEY

COMMIT_URL: Final = "https://github.com/openpickleball/backend/commit/"
NOT_KEPT: Final = "Load the page again to check"


# What runs


@dataclass(frozen=True, slots=True)
class Reported:
    """What the markers say. The web's time is that of the release this
    process runs, which another process may have left behind."""

    web_at: datetime | None
    worker: str | None
    worker_at: datetime | None


def _read_reported() -> Reported:
    running = running_release()
    web = newest_marker(ReleaseKind.WEB, running) if running else None
    worker = newest_marker(ReleaseKind.WORKER)
    return Reported(
        web_at=web.at if web else None,
        worker=worker.value if worker else None,
        worker_at=worker.at if worker else None,
    )


def reported(view: View) -> Reported:
    return view.need("reported_releases", _read_reported)


def _release_row(
    process: str, release: str | None, at: datetime | None, view: View, *, none: str
) -> dict[str, str]:
    return {
        "process": process,
        "release": release or none,
        "href": COMMIT_URL + release if release and is_commit(release) else "",
        "reported": time_text(at, view, none="not reported yet"),
    }


def running(view: View) -> dict[str, Any]:
    found = reported(view)
    # Never the value itself: it could be anything.
    unknown = (
        "set, but not a commit or a version" if settings.SENTRY_RELEASE else "not set"
    )
    return {
        "rows": [
            _release_row("Web", running_release(), found.web_at, view, none=unknown),
            _release_row("Worker", found.worker, found.worker_at, view, none="unknown"),
        ]
    }


# The facts


def unapplied(view: View) -> int | None:
    """The migrations not applied. None on a refresh that has no kept count."""
    kept = kept_check(view, "unapplied_migrations", operations.unapplied_migrations)
    if not kept.ok:
        raise Unavailable
    return kept.value


def unapplied_text(view: View) -> str:
    kept = kept_check(view, "unapplied_migrations", operations.unapplied_migrations)
    if not kept.ok:
        raise Unavailable
    if kept.checked_at is None:
        return NOT_KEPT
    return f"{kept.value:,}, checked {kept.checked_at:%H:%M} UTC"


def _read_status_check() -> datetime | None:
    """What the alert of #544 last stored (``config/status_page_alert.py``)."""
    stored: object = cache.get(LAST_CHECK_CACHE_KEY)
    if stored is None:
        return None
    if not isinstance(stored, datetime) or stored.utcoffset() is None:
        raise TypeError("the stored check is not an aware datetime")
    return stored


def last_status_check(view: View) -> datetime | None:
    """None when OPEN does not ask, or knows of no check that succeeded."""
    if not settings.STATUS_CHECKS_ALERT_ENABLED:
        return None
    if not view.cache_answers:
        raise Unavailable
    return view.need("last_status_check", _read_status_check, database=False)


def status_check_text(view: View) -> str:
    if not settings.STATUS_CHECKS_ALERT_ENABLED:
        return "Not checked"
    return time_text(last_status_check(view), view, none="none known")


# The versions


def _postgres_version() -> str:
    with connection.cursor() as cursor:
        cursor.execute("SHOW server_version_num")
        [number] = cursor.fetchone() or [""]
    major, minor = divmod(int(number), 10_000)
    return f"{major}.{minor}"


def _valkey_version(view: View) -> str:
    # With the cache down, asking the same Valkey would only wait again.
    if not view.cache_answers:
        return UNAVAILABLE
    kept = kept_check(view, "valkey_version", operations.valkey_version, database=False)
    if not kept.ok:
        return UNAVAILABLE
    return kept.value or NOT_KEPT


def _parameter_set() -> str:
    """The set OPEN loads, and the fingerprint the engine gives it."""
    fingerprint = live_config().parameter_fingerprint
    return f"{settings.OPEN_ENGINE_PARAMETER_SET}, fingerprint {fingerprint}"


def versions(view: View) -> dict[str, Any]:
    """Each one alone, so one that fails leaves the others."""

    def read(name: str, get: Callable[[], str], *, database: bool = False) -> str:
        found = view.check(name, get, database=database)
        return found.value if found.value is not None else UNAVAILABLE

    return {
        "rows": [
            ("Python", platform.python_version()),
            ("Django", django.get_version()),
            (
                "Postgres",
                read("postgres_version", lambda: _postgres_version(), database=True),
            ),
            ("Valkey", _valkey_version(view)),
            ("Celery", celery.__version__),
            ("Rating engine", read("engine_version", lambda: engine_version())),
            ("Rating spec", settings.OPEN_RATING_SPEC_VERSION),
            ("Parameter set", read("parameter_set", _parameter_set)),
        ]
    }


# The settings


# They print, keep, or drop each message.
_SEND_NOTHING: Final = frozenset(
    {
        "django.core.mail.backends.console.EmailBackend",
        "django.core.mail.backends.dummy.EmailBackend",
        "django.core.mail.backends.filebased.EmailBackend",
        "django.core.mail.backends.locmem.EmailBackend",
        "anymail.backends.console.EmailBackend",
        "anymail.backends.test.EmailBackend",
    }
)


def _sends_email() -> bool:
    return settings.EMAIL_BACKEND not in _SEND_NOTHING


def _keeps_pictures() -> bool:
    backend: str = settings.STORAGES["profile_pictures"]["BACKEND"]
    return backend == "storages.backends.s3.S3Storage"


type Setting = tuple[str, Callable[[], bool]]

# The only settings the page tells about. Each function returns a bool, so no
# value can reach the page. Read OD3 before adding one.
SWITCHES: Final[tuple[Setting, ...]] = (
    ("Debug mode", lambda: settings.DEBUG),
    ("Partner sandbox", lambda: settings.OPEN_SANDBOX),
    (
        "Content Security Policy enforced",
        lambda: settings.CONTENT_SECURITY_POLICY is not None,
    ),
    ("Database connection pool", lambda: settings.DATABASE_POOLED),
    ("Sentry logs", lambda: settings.SENTRY_ENABLE_LOGS),
    ("Status page check alert", lambda: settings.STATUS_CHECKS_ALERT_ENABLED),
    ("Sign in with Google", lambda: "google" in settings.SOCIALACCOUNT_PROVIDERS),
    ("Sign in with Facebook", lambda: "facebook" in settings.SOCIALACCOUNT_PROVIDERS),
)
SERVICES: Final[tuple[Setting, ...]] = (
    ("Sentry", lambda: bool(settings.SENTRY_DSN)),
    ("Email", _sends_email),
    ("Picture storage", _keeps_pictures),
    ("Push", lambda: bool(settings.VAPID_PRIVATE_KEY)),
)


def _rows(listed: tuple[Setting, ...], yes: str, no: str) -> dict[str, Any]:
    return {"rows": [(title, yes if is_on() else no) for title, is_on in listed]}


def switches(view: View) -> dict[str, Any]:
    return _rows(SWITCHES, "on", "off")


def services(view: View) -> dict[str, Any]:
    return _rows(SERVICES, "set", "not set")
