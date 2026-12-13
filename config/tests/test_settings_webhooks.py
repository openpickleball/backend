"""The webhook endpoint settings (#84).

``WEBHOOK_SECRET_OVERLAP_HOURS`` is whole hours from 0 to 8760 (default
24; 0 ends the old signing secret at rotation), and
``WEBHOOK_ENDPOINTS_PER_APPLICATION`` a whole number from 1 (default 5).
A bad value stops startup, naming the variable, never echoing the value.
"""

import json

import pytest

from config.tests.test_settings import LOCAL_DEBUG, _run

OVERLAP = "WEBHOOK_SECRET_OVERLAP_HOURS"
LIMIT = "WEBHOOK_ENDPOINTS_PER_APPLICATION"
PRINT = f"""
import django
from django.conf import settings
django.setup()
print([settings.{OVERLAP}, settings.{LIMIT}])
"""


def _loaded(env: dict[str, str]) -> list[int]:
    result = _run(["-c", PRINT], {**LOCAL_DEBUG, **env})
    assert result.returncode == 0, result.stderr
    loaded: list[int] = json.loads(result.stdout)
    return loaded


@pytest.mark.parametrize("env", [{}, {OVERLAP: "", LIMIT: " "}])
def test_unset_or_empty_gives_the_defaults(env: dict[str, str]) -> None:
    assert _loaded(env) == [24, 5]


def test_whole_numbers_are_read() -> None:
    assert _loaded({OVERLAP: "0", LIMIT: "12"}) == [0, 12]


@pytest.mark.parametrize(
    ("name", "value"),
    [(OVERLAP, "8761"), (OVERLAP, "one-MARKER"), (LIMIT, "0"), (LIMIT, "one-MARKER")],
)
def test_a_bad_value_stops_startup_without_echoing_it(name: str, value: str) -> None:
    result = _run(["manage.py", "check"], {**LOCAL_DEBUG, name: value})

    assert result.returncode != 0
    assert "ImproperlyConfigured" in result.stderr
    assert name in result.stderr
    assert "MARKER" not in result.stderr + result.stdout
