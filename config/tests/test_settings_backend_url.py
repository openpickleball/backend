"""BACKEND_URL: optional, an exact origin, https with DEBUG off (#306).

Emails load the OPEN logo from it (ADR 0044, ADR 0104). Empty is
allowed, so a deployment without it still sends every email, with the
wordmark as text. A bad value stops startup, naming the variable and
never echoing the value. Each case runs in a fresh process.
"""

import json

import pytest

from config.tests.test_settings import LOCAL_DEBUG, PRODUCTION_LIKE, _run

NAME = "BACKEND_URL"

# A made-up host that must never appear in any output.
MARKER = "backend-plain-k7v.example.org"

PRINT_BACKEND = """
import json
import django
from django.conf import settings
django.setup()
print(json.dumps(settings.BACKEND_URL))
"""


@pytest.mark.parametrize("env", [PRODUCTION_LIKE, LOCAL_DEBUG])
def test_empty_loads_as_empty(env: dict[str, str]) -> None:
    result = _run(["-c", PRINT_BACKEND], {**env, NAME: ""})

    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == ""


def test_https_with_debug_off_loads() -> None:
    result = _run(
        ["-c", PRINT_BACKEND], {**PRODUCTION_LIKE, NAME: "https://api.example.org"}
    )

    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == "https://api.example.org"


def test_http_with_debug_off_stops_startup_without_echoing_it() -> None:
    result = _run(["manage.py", "check"], {**PRODUCTION_LIKE, NAME: f"http://{MARKER}"})

    assert result.returncode != 0
    assert "ImproperlyConfigured" in result.stderr
    assert NAME in result.stderr
    assert "https" in result.stderr
    assert MARKER not in result.stdout + result.stderr


@pytest.mark.parametrize(
    "value",
    [
        f"https://{MARKER}/",
        f"https://{MARKER}/static",
        f"https://{MARKER}?a=1",
        f"https://{MARKER}:443",
        f"ftp://{MARKER}",
    ],
)
def test_a_value_that_is_not_an_origin_stops_startup(value: str) -> None:
    result = _run(["manage.py", "check"], {**PRODUCTION_LIKE, NAME: value})

    assert result.returncode != 0
    assert "ImproperlyConfigured" in result.stderr
    assert NAME in result.stderr
    assert MARKER not in result.stdout + result.stderr


def test_debug_on_allows_http() -> None:
    result = _run(["-c", PRINT_BACKEND], {**LOCAL_DEBUG, NAME: "http://localhost:8000"})

    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == "http://localhost:8000"
