"""The OPEN_SANDBOX setting (#74, ADR 0114).

A sandbox deployment is the backend a partner runs on their own machine.
``OPEN_SANDBOX`` is off unless set, and settings refuse it with DEBUG off,
so a production deployment (DEBUG off) can never be a sandbox. The sandbox
activity middleware is in MIDDLEWARE only when it is on. Settings are read
once at import, so each case starts a fresh Python process.
"""

import json
import subprocess
import sys

from config.tests.test_settings import BASE_DIR, LOCAL_DEBUG, PRODUCTION_LIKE, _env

MIDDLEWARE = "apps.sandbox.middleware.SandboxActivityMiddleware"

PRINT_SANDBOX_SETTINGS = """
import json
import django
from django.conf import settings
django.setup()
print(json.dumps({
    'OPEN_SANDBOX': settings.OPEN_SANDBOX,
    'MIDDLEWARE': settings.MIDDLEWARE,
    'INSTALLED_APPS': settings.INSTALLED_APPS,
}))
"""


def _run(values: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-c", PRINT_SANDBOX_SETTINGS],
        cwd=BASE_DIR,
        env=_env(values),
        capture_output=True,
        text=True,
        timeout=60,
    )


def _settings(values: dict[str, str]) -> dict[str, object]:
    result = _run(values)
    assert result.returncode == 0, result.stderr
    loaded: dict[str, object] = json.loads(result.stdout)
    return loaded


def test_unset_is_off_and_leaves_the_middleware_out() -> None:
    values = _settings({**LOCAL_DEBUG, "OPEN_SANDBOX": ""})
    assert values["OPEN_SANDBOX"] is False
    assert MIDDLEWARE not in values["MIDDLEWARE"]  # type: ignore[operator]


def test_the_app_is_installed_either_way() -> None:
    # Its commands must exist to refuse outside a sandbox.
    values = _settings({**LOCAL_DEBUG, "OPEN_SANDBOX": ""})
    assert "apps.sandbox" in values["INSTALLED_APPS"]  # type: ignore[operator]


def test_on_with_debug_on_adds_the_middleware_last() -> None:
    values = _settings({**LOCAL_DEBUG, "OPEN_SANDBOX": "true"})
    assert values["OPEN_SANDBOX"] is True
    middleware = values["MIDDLEWARE"]
    assert isinstance(middleware, list)
    assert middleware[-1] == MIDDLEWARE
    assert middleware.count(MIDDLEWARE) == 1


def test_off_with_debug_off_loads() -> None:
    values = _settings({**PRODUCTION_LIKE, "OPEN_SANDBOX": "false"})
    assert values["OPEN_SANDBOX"] is False


def test_on_with_debug_off_stops_startup() -> None:
    result = _run({**PRODUCTION_LIKE, "OPEN_SANDBOX": "true"})
    assert result.returncode != 0
    assert "ImproperlyConfigured" in result.stderr
    assert "OPEN_SANDBOX" in result.stderr


def test_a_bad_value_stops_startup_without_echoing_it() -> None:
    result = _run({**LOCAL_DEBUG, "OPEN_SANDBOX": "maybe-later"})
    assert result.returncode != 0
    assert "ImproperlyConfigured" in result.stderr
    assert "OPEN_SANDBOX" in result.stderr
    assert "maybe-later" not in result.stderr
