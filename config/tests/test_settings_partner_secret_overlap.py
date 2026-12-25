"""The client secret rotation overlap (#118).

``PARTNER_CLIENT_SECRET_OVERLAP_HOURS`` is whole hours from 0 to 8760
(default 24; 0 ends the previous secret at rotation). A bad value stops
startup, naming the variable, never echoing the value.
"""

import json

import pytest

from config.tests.test_settings import LOCAL_DEBUG, _run

NAME = "PARTNER_CLIENT_SECRET_OVERLAP_HOURS"
PRINT = f"""
import django
from django.conf import settings
django.setup()
print(settings.{NAME})
"""


def _loaded(env: dict[str, str]) -> int:
    result = _run(["-c", PRINT], {**LOCAL_DEBUG, **env})
    assert result.returncode == 0, result.stderr
    loaded: int = json.loads(result.stdout)
    return loaded


@pytest.mark.parametrize("value", [None, "", "  "])
def test_unset_or_empty_gives_24(value: str | None) -> None:
    assert _loaded({} if value is None else {NAME: value}) == 24


@pytest.mark.parametrize(("value", "hours"), [(" 0 ", 0), ("48", 48), ("8760", 8760)])
def test_whole_hours_are_read(value: str, hours: int) -> None:
    assert _loaded({NAME: value}) == hours


@pytest.mark.parametrize("value", ["8761", "-1", "one-MARKER", "1.5"])
def test_a_bad_value_stops_startup_without_echoing_it(value: str) -> None:
    result = _run(["manage.py", "check"], {**LOCAL_DEBUG, NAME: value})

    assert result.returncode != 0
    assert "ImproperlyConfigured" in result.stderr
    assert NAME in result.stderr
    assert f"={value}" not in result.stderr
    assert "MARKER" not in result.stderr
    assert "MARKER" not in result.stdout
