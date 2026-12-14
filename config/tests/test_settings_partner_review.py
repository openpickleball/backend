"""PARTNER_REVIEW_FLAG_COUNT (#560, ADR 0128).

How many unusual submission flags on a Partner Application's direct
matches open an app review. A whole number. Unset or empty gives 3. A bad
value stops startup, naming the variable, never echoing the value.
"""

import json

import pytest

from config.tests.test_settings import LOCAL_DEBUG, _run

COUNT = "PARTNER_REVIEW_FLAG_COUNT"
PRINT = f"""
import json
import django
from django.conf import settings
django.setup()
print(json.dumps(settings.{COUNT}))
"""


def _value(env: dict[str, str]) -> int:
    result = _run(["-c", PRINT], {**LOCAL_DEBUG, **env})
    assert result.returncode == 0, result.stderr
    value: int = json.loads(result.stdout)
    return value


def test_the_default() -> None:
    assert _value({}) == 3
    assert _value({COUNT: " "}) == 3


def test_whole_numbers_within_the_range() -> None:
    assert _value({COUNT: "1"}) == 1
    assert _value({COUNT: "1000000"}) == 1000000


def test_it_is_not_the_organizer_setting() -> None:
    assert _value({"ORGANIZER_REREVIEW_FLAG_COUNT": "7"}) == 3


@pytest.mark.parametrize("value", ["0", "1000001", "three-MARKER"])
def test_a_bad_value_stops_startup_without_echoing_it(value: str) -> None:
    result = _run(["manage.py", "check"], {**LOCAL_DEBUG, COUNT: value})

    assert result.returncode != 0
    assert "ImproperlyConfigured" in result.stderr
    assert COUNT in result.stderr
    assert "MARKER" not in result.stderr
    assert "MARKER" not in result.stdout
