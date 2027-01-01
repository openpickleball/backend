"""The OAuth token lifetimes and token endpoint throttle settings (#28).

``OAUTH_ACCESS_TOKEN_EXPIRE_SECONDS`` is whole seconds from 60 to 3600
(default 3600). ``OAUTH_REFRESH_TOKEN_EXPIRE_DAYS`` is whole days from 1
to 36500 (default 30). ``OAUTH_TOKEN_THROTTLE_PER_MINUTE`` (default 30)
and ``OAUTH_TOKEN_THROTTLE_PER_DAY`` (default 1000), and
``TOKEN_EXCHANGE_THROTTLE_PER_MINUTE`` (default 60) and
``TOKEN_EXCHANGE_THROTTLE_PER_DAY`` (default 3000, #945), are whole numbers
from 1 to 1000000. The refresh token grace period is fixed at 0, never read
from the environment: django-oauth-toolkit refuses any other value with
hashed token storage. A bad value stops startup, naming the variable and
never echoing the value. Settings are read once at import, so each case
starts a fresh Python process.
"""

import json
import subprocess
import sys

import pytest

from config.tests.test_settings import BASE_DIR, LOCAL_DEBUG, _env

DEFAULTS = {
    "OAUTH_ACCESS_TOKEN_EXPIRE_SECONDS": 3600,
    "OAUTH_REFRESH_TOKEN_EXPIRE_DAYS": 30,
    "OAUTH_TOKEN_THROTTLE_PER_MINUTE": 30,
    "OAUTH_TOKEN_THROTTLE_PER_DAY": 1000,
    "OAUTH_ASSISTANT_THROTTLE_PER_MINUTE": 600,
    "OAUTH_ASSISTANT_THROTTLE_PER_DAY": 100_000,
    "OAUTH_ASSISTANT_PLAYER_THROTTLE_PER_MINUTE": 10,
    "OAUTH_ASSISTANT_PLAYER_THROTTLE_PER_DAY": 100,
    "TOKEN_EXCHANGE_THROTTLE_PER_MINUTE": 60,
    "TOKEN_EXCHANGE_THROTTLE_PER_DAY": 3000,
}
# Set in a case to show it is never read.
GRACE = "OAUTH_REFRESH_TOKEN_GRACE_PERIOD_SECONDS"
OAUTH_VARS = (*DEFAULTS, GRACE)
PROVIDER_KEYS = (
    "ACCESS_TOKEN_EXPIRE_SECONDS",
    "REFRESH_TOKEN_EXPIRE_SECONDS",
    "REFRESH_TOKEN_GRACE_PERIOD_SECONDS",
    "ROTATE_REFRESH_TOKEN",
    "REFRESH_TOKEN_REUSE_PROTECTION",
)

PRINT = f"""
import json
import django
from django.conf import settings
django.setup()
loaded = {{name: getattr(settings, name) for name in {tuple(DEFAULTS)!r}}}
loaded["provider"] = {{
    key: settings.OAUTH2_PROVIDER[key] for key in {PROVIDER_KEYS!r}
}}
print(json.dumps(loaded))
"""


def _run(args: list[str], values: dict[str, str]) -> subprocess.CompletedProcess[str]:
    """Run with every OAuth variable set ('' means absent)."""
    env = _env(LOCAL_DEBUG)
    for name in OAUTH_VARS:
        env[name] = values.get(name, "")
    return subprocess.run(
        [sys.executable, *args],
        cwd=BASE_DIR,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )


def _loaded(values: dict[str, str]) -> dict[str, object]:
    result = _run(["-c", PRINT], values)
    assert result.returncode == 0, result.stderr
    loaded: dict[str, object] = json.loads(result.stdout)
    return loaded


def _assert_refused(name: str, value: str) -> None:
    result = _run(["manage.py", "check"], {name: value})

    assert result.returncode != 0
    assert "ImproperlyConfigured" in result.stderr
    assert name in result.stderr
    assert f"={value}" not in result.stderr
    assert "MARKER" not in result.stderr
    assert "MARKER" not in result.stdout


def test_unset_gives_the_defaults() -> None:
    loaded = _loaded({})

    assert {name: loaded[name] for name in DEFAULTS} == DEFAULTS
    assert loaded["provider"] == {
        "ACCESS_TOKEN_EXPIRE_SECONDS": 3600,
        "REFRESH_TOKEN_EXPIRE_SECONDS": 30 * 86400,
        "REFRESH_TOKEN_GRACE_PERIOD_SECONDS": 0,
        "ROTATE_REFRESH_TOKEN": True,
        "REFRESH_TOKEN_REUSE_PROTECTION": True,
    }


@pytest.mark.parametrize("value", ["", "  "])
def test_empty_gives_the_defaults(value: str) -> None:
    loaded = _loaded(dict.fromkeys(DEFAULTS, value))

    assert {name: loaded[name] for name in DEFAULTS} == DEFAULTS


def test_whole_numbers_are_read_into_the_provider_settings() -> None:
    loaded = _loaded(
        {
            "OAUTH_ACCESS_TOKEN_EXPIRE_SECONDS": " 600 ",
            "OAUTH_REFRESH_TOKEN_EXPIRE_DAYS": "7",
            "OAUTH_TOKEN_THROTTLE_PER_MINUTE": "5",
            "OAUTH_TOKEN_THROTTLE_PER_DAY": "50",
        }
    )

    assert loaded["OAUTH_ACCESS_TOKEN_EXPIRE_SECONDS"] == 600
    assert loaded["OAUTH_REFRESH_TOKEN_EXPIRE_DAYS"] == 7
    assert loaded["OAUTH_TOKEN_THROTTLE_PER_MINUTE"] == 5
    assert loaded["OAUTH_TOKEN_THROTTLE_PER_DAY"] == 50
    provider = loaded["provider"]
    assert isinstance(provider, dict)
    assert provider["ACCESS_TOKEN_EXPIRE_SECONDS"] == 600
    assert provider["REFRESH_TOKEN_EXPIRE_SECONDS"] == 7 * 86400


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("OAUTH_ACCESS_TOKEN_EXPIRE_SECONDS", "60"),
        ("OAUTH_ACCESS_TOKEN_EXPIRE_SECONDS", "3600"),
        ("OAUTH_REFRESH_TOKEN_EXPIRE_DAYS", "1"),
        ("OAUTH_REFRESH_TOKEN_EXPIRE_DAYS", "36500"),
        ("OAUTH_TOKEN_THROTTLE_PER_MINUTE", "1"),
        ("OAUTH_TOKEN_THROTTLE_PER_DAY", "1000000"),
        ("OAUTH_ASSISTANT_THROTTLE_PER_MINUTE", "1"),
        ("OAUTH_ASSISTANT_THROTTLE_PER_DAY", "1000000"),
        ("OAUTH_ASSISTANT_PLAYER_THROTTLE_PER_MINUTE", "1"),
        ("OAUTH_ASSISTANT_PLAYER_THROTTLE_PER_DAY", "1000000"),
        ("TOKEN_EXCHANGE_THROTTLE_PER_MINUTE", "1"),
        ("TOKEN_EXCHANGE_THROTTLE_PER_DAY", "1000000"),
    ],
)
def test_the_bounds_are_accepted(name: str, value: str) -> None:
    assert _loaded({name: value})[name] == int(value)


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("OAUTH_ACCESS_TOKEN_EXPIRE_SECONDS", "59"),
        ("OAUTH_ACCESS_TOKEN_EXPIRE_SECONDS", "3601"),
        ("OAUTH_ACCESS_TOKEN_EXPIRE_SECONDS", "86400"),
        ("OAUTH_ACCESS_TOKEN_EXPIRE_SECONDS", "0"),
        ("OAUTH_ACCESS_TOKEN_EXPIRE_SECONDS", "1h-MARKER"),
        ("OAUTH_REFRESH_TOKEN_EXPIRE_DAYS", "0"),
        ("TOKEN_EXCHANGE_THROTTLE_PER_MINUTE", "0"),
        ("TOKEN_EXCHANGE_THROTTLE_PER_DAY", "1000001"),
        ("TOKEN_EXCHANGE_THROTTLE_PER_DAY", "many-MARKER"),
        ("OAUTH_REFRESH_TOKEN_EXPIRE_DAYS", "36501"),
        ("OAUTH_REFRESH_TOKEN_EXPIRE_DAYS", "-1"),
        ("OAUTH_REFRESH_TOKEN_EXPIRE_DAYS", "30d-MARKER"),
        ("OAUTH_TOKEN_THROTTLE_PER_MINUTE", "0"),
        ("OAUTH_TOKEN_THROTTLE_PER_MINUTE", "1000001"),
        ("OAUTH_TOKEN_THROTTLE_PER_MINUTE", "30/m-MARKER"),
        ("OAUTH_TOKEN_THROTTLE_PER_DAY", "0"),
        ("OAUTH_TOKEN_THROTTLE_PER_DAY", "1.5"),
        ("OAUTH_TOKEN_THROTTLE_PER_DAY", "ten-MARKER"),
        ("OAUTH_ASSISTANT_THROTTLE_PER_MINUTE", "0"),
        ("OAUTH_ASSISTANT_THROTTLE_PER_MINUTE", "600/m-MARKER"),
        ("OAUTH_ASSISTANT_THROTTLE_PER_DAY", "1000001"),
        ("OAUTH_ASSISTANT_PLAYER_THROTTLE_PER_MINUTE", "0"),
        ("OAUTH_ASSISTANT_PLAYER_THROTTLE_PER_DAY", "a-hundred-MARKER"),
    ],
)
def test_a_bad_value_stops_startup_without_echoing_it(name: str, value: str) -> None:
    _assert_refused(name, value)


def test_the_grace_period_is_not_read_from_the_environment() -> None:
    loaded = _loaded({GRACE: "120"})

    provider = loaded["provider"]
    assert isinstance(provider, dict)
    assert provider["REFRESH_TOKEN_GRACE_PERIOD_SECONDS"] == 0


def test_the_defaults_pass_the_system_checks() -> None:
    result = _run(["manage.py", "check", "--fail-level", "ERROR"], {})

    assert result.returncode == 0, result.stderr
