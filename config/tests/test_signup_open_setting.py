"""The signup switch, ``SIGNUP_OPEN`` (#68, ADR 0122).

Unset or empty, signup is open with DEBUG on and closed with DEBUG off.
A true or false word sets it either way. Any other value stops startup,
naming the variable and never the value.
"""

import json

import pytest

from config.tests.test_settings import LOCAL_DEBUG, PRODUCTION_LIKE, _run

PRINT = """
import json
import django
from django.conf import settings
django.setup()
print(json.dumps({'SIGNUP_OPEN': settings.SIGNUP_OPEN}))
"""


def _signup_open(values: dict[str, str]) -> object:
    result = _run(["-c", PRINT], values)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)["SIGNUP_OPEN"]


def test_closed_by_default_with_debug_off() -> None:
    assert _signup_open(PRODUCTION_LIKE) is False


def test_open_by_default_with_debug_on() -> None:
    assert _signup_open(LOCAL_DEBUG) is True


@pytest.mark.parametrize(
    ("base", "value", "expected"),
    [
        (PRODUCTION_LIKE, "true", True),
        (PRODUCTION_LIKE, " Yes ", True),
        (PRODUCTION_LIKE, "false", False),
        (LOCAL_DEBUG, "false", False),
        (LOCAL_DEBUG, "off", False),
        (LOCAL_DEBUG, "1", True),
    ],
)
def test_a_true_or_false_word_is_honored(
    base: dict[str, str], value: str, expected: bool
) -> None:
    assert _signup_open({**base, "SIGNUP_OPEN": value}) is expected


@pytest.mark.parametrize("base", [PRODUCTION_LIKE, LOCAL_DEBUG])
def test_a_bad_value_stops_startup_without_echoing_it(base: dict[str, str]) -> None:
    result = _run(["manage.py", "check"], {**base, "SIGNUP_OPEN": "maybe-open-x7"})

    assert result.returncode != 0
    assert "ImproperlyConfigured" in result.stderr
    assert "SIGNUP_OPEN" in result.stderr
    assert "maybe-open-x7" not in result.stderr
