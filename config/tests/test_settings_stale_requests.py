"""ORGANIZER_VERIFICATION_REQUEST_DAYS and ORGANIZER_REREVIEW_FLAG_COUNT
(#394).

The days are a whole number from 1 to 36500 (default 14), the count a
whole number from 1 to 1000000 (default 3). Unset or empty gives the
default. A bad value stops startup, naming the variable, never echoing
the value.
"""

import json

import pytest

from config.tests.test_settings import LOCAL_DEBUG, _run

DAYS = "ORGANIZER_VERIFICATION_REQUEST_DAYS"
COUNT = "ORGANIZER_REREVIEW_FLAG_COUNT"
PRINT = """
import json
import django
from django.conf import settings
django.setup()
print(json.dumps(settings.{name}))
"""


def _value(name: str, env: dict[str, str]) -> int:
    result = _run(["-c", PRINT.format(name=name)], {**LOCAL_DEBUG, **env})
    assert result.returncode == 0, result.stderr
    value: int = json.loads(result.stdout)
    return value


@pytest.mark.parametrize(("name", "default"), [(DAYS, 14), (COUNT, 3)])
@pytest.mark.parametrize("value", ["", "  "])
def test_empty_gives_the_default(name: str, default: int, value: str) -> None:
    assert _value(name, {name: value}) == default


@pytest.mark.parametrize(("name", "default"), [(DAYS, 14), (COUNT, 3)])
def test_unset_gives_the_default(name: str, default: int) -> None:
    assert _value(name, {}) == default


@pytest.mark.parametrize("name", [DAYS, COUNT])
def test_a_whole_number(name: str) -> None:
    assert _value(name, {name: " 7 "}) == 7


@pytest.mark.parametrize(
    ("name", "value"),
    [
        (DAYS, "0"),
        (DAYS, "36501"),
        (DAYS, "seven-MARKER"),
        (COUNT, "0"),
        (COUNT, "1.5"),
        (COUNT, "three-MARKER"),
    ],
)
def test_a_bad_value_stops_startup_without_echoing_it(name: str, value: str) -> None:
    result = _run(["manage.py", "check"], {**LOCAL_DEBUG, name: value})

    assert result.returncode != 0
    assert "ImproperlyConfigured" in result.stderr
    assert name in result.stderr
    assert f"={value}" not in result.stderr
    assert "MARKER" not in result.stderr
    assert "MARKER" not in result.stdout
