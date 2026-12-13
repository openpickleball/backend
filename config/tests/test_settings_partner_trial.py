"""PARTNER_TRIAL_MATCHES and PARTNER_TRIAL_DAYS (#557, ADR 0128).

How many confirmed direct matches and how many days a Partner
Application's trial needs before it ends. Whole numbers. Unset or empty
gives 25 and 30. A bad value stops startup, naming the variable, never
echoing the value.
"""

import json

import pytest

from config.tests.test_settings import LOCAL_DEBUG, _run

MATCHES = "PARTNER_TRIAL_MATCHES"
DAYS = "PARTNER_TRIAL_DAYS"
PRINT = f"""
import json
import django
from django.conf import settings
django.setup()
print(json.dumps([settings.{MATCHES}, settings.{DAYS}]))
"""


def _values(env: dict[str, str]) -> list[int]:
    result = _run(["-c", PRINT], {**LOCAL_DEBUG, **env})
    assert result.returncode == 0, result.stderr
    values: list[int] = json.loads(result.stdout)
    return values


def test_the_defaults() -> None:
    assert _values({}) == [25, 30]
    assert _values({MATCHES: " ", DAYS: ""}) == [25, 30]


def test_whole_numbers_within_the_ranges() -> None:
    assert _values({MATCHES: "1", DAYS: "1"}) == [1, 1]
    assert _values({MATCHES: "1000000", DAYS: "36500"}) == [1000000, 36500]


def test_they_are_not_the_organizer_trials_settings() -> None:
    assert _values({"ORGANIZER_TRIAL_MATCHES": "3", "ORGANIZER_TRIAL_DAYS": "4"}) == [
        25,
        30,
    ]


@pytest.mark.parametrize(
    ("name", "value"),
    [
        (MATCHES, "0"),
        (MATCHES, "1000001"),
        (MATCHES, "two-MARKER"),
        (DAYS, "0"),
        (DAYS, "36501"),
        (DAYS, "7days-MARKER"),
    ],
)
def test_a_bad_value_stops_startup_without_echoing_it(name: str, value: str) -> None:
    result = _run(["manage.py", "check"], {**LOCAL_DEBUG, name: value})

    assert result.returncode != 0
    assert "ImproperlyConfigured" in result.stderr
    assert name in result.stderr
    assert "MARKER" not in result.stderr
    assert "MARKER" not in result.stdout
