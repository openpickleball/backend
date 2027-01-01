"""``ADMIN_REQUIRE_PASSKEY``: whether the admin takes only a passkey (issue
#979, ADR 0158).

Off by default. On without ``ADMIN_WEBAUTHN_ORIGIN`` the admin would take
nothing, so startup stops and names both variables. Settings cases run in a
fresh process, as in ``config/tests/test_settings.py``. Made-up values only.
"""

import pytest

from config.test_runner import _TEST_OVERRIDES
from config.tests.test_settings import LOCAL_DEBUG, PRODUCTION_LIKE, _check, _run

NAME = "ADMIN_REQUIRE_PASSKEY"
ORIGIN = "ADMIN_WEBAUTHN_ORIGIN"
ADMIN_ORIGIN = "https://api.example.org"

# A made-up value that must never appear in any output.
MARKER = "flag-marker-q4z"


def _print(module: str = "config.settings") -> list[str]:
    return ["-c", f"import {module} as s; print(repr(s.{NAME}))"]


@pytest.mark.parametrize("origin", ["", ADMIN_ORIGIN])
def test_it_is_off_by_default(origin: str) -> None:
    result = _run(_print(), {**PRODUCTION_LIKE, NAME: "", ORIGIN: origin})

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "False"


def test_it_turns_on_with_the_admins_origin() -> None:
    result = _run(_print(), {**PRODUCTION_LIKE, NAME: "true", ORIGIN: ADMIN_ORIGIN})

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "True"


@pytest.mark.parametrize("values", [PRODUCTION_LIKE, LOCAL_DEBUG])
def test_on_without_the_origin_stops_startup(values: dict[str, str]) -> None:
    result = _check({**values, NAME: "true", ORIGIN: ""})

    assert result.returncode != 0
    assert "ImproperlyConfigured" in result.stderr
    assert NAME in result.stderr
    assert ORIGIN in result.stderr


def test_a_bad_value_stops_startup_without_echoing_it() -> None:
    result = _check({**PRODUCTION_LIKE, NAME: MARKER, ORIGIN: ADMIN_ORIGIN})

    assert result.returncode != 0
    assert NAME in result.stderr
    assert MARKER not in result.stdout + result.stderr


def test_tests_run_with_it_off_whatever_the_environment_says() -> None:
    """A developer may turn it on in .env to try it in the local admin."""
    values = {**LOCAL_DEBUG, NAME: "true", ORIGIN: "http://localhost:8000"}

    result = _run(_print("config.settings_test"), values)

    assert _TEST_OVERRIDES.get(NAME) is False
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "False"
