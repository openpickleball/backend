"""OPEN_RATING_DELAY_THRESHOLD_SECONDS (#140, ADR 0069).

A whole number of seconds from 60 to 86400. Unset or empty gives the
default, 3600. A bad value stops startup, naming the variable, never
echoing the value.
"""

import pytest

from config.tests.test_settings import LOCAL_DEBUG, _run

PRINT = """
import django
from django.conf import settings
django.setup()
print(settings.OPEN_RATING_DELAY_THRESHOLD_SECONDS)
"""

NAME = "OPEN_RATING_DELAY_THRESHOLD_SECONDS"


def _seconds(env: dict[str, str]) -> int:
    result = _run(["-c", PRINT], {**LOCAL_DEBUG, **env})
    assert result.returncode == 0, result.stderr
    return int(result.stdout)


@pytest.mark.parametrize("value", ["", "  "])
def test_empty_gives_the_default(value: str) -> None:
    assert _seconds({NAME: value}) == 3600


@pytest.mark.parametrize(
    ("value", "seconds"), [("60", 60), (" 900 ", 900), ("86400", 86400)]
)
def test_a_whole_number_of_seconds(value: str, seconds: int) -> None:
    assert _seconds({NAME: value}) == seconds


@pytest.mark.parametrize("value", ["0", "59", "86401", "1h", "1.5", "seven-MARKER"])
def test_a_bad_value_stops_startup_without_echoing_it(value: str) -> None:
    result = _run(["manage.py", "check"], {**LOCAL_DEBUG, NAME: value})

    assert result.returncode != 0
    assert "ImproperlyConfigured" in result.stderr
    assert NAME in result.stderr
    assert f"={value}" not in result.stderr
    assert "MARKER" not in result.stderr
