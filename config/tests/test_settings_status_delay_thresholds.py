"""OPEN_EMAIL_DELAY_THRESHOLD_SECONDS and OPEN_WEBHOOK_DELAY_THRESHOLD_SECONDS
(#605, ADR 0112).

Each is a whole number of seconds from its minimum to 86400. Unset or
empty gives the default. The minimums sit above the email send task's
whole retry chain and above the longest webhook endpoint rest, so a busy
worker is not reported as delayed. A bad value stops startup, naming the
variable, never echoing the value.
"""

import pytest

from config.tests.test_settings import LOCAL_DEBUG, _run

PRINT = """
import django
from django.conf import settings
django.setup()
print(getattr(settings, {name!r}))
"""

# name, default, minimum
THRESHOLDS = [
    ("OPEN_EMAIL_DELAY_THRESHOLD_SECONDS", 1800, 1500),
    ("OPEN_WEBHOOK_DELAY_THRESHOLD_SECONDS", 3600, 2400),
]


def _seconds(name: str, env: dict[str, str]) -> int:
    result = _run(["-c", PRINT.format(name=name)], {**LOCAL_DEBUG, **env})
    assert result.returncode == 0, result.stderr
    return int(result.stdout)


@pytest.mark.parametrize(("name", "default", "minimum"), THRESHOLDS)
@pytest.mark.parametrize("value", ["", "  "])
def test_empty_gives_the_default(
    name: str, default: int, minimum: int, value: str
) -> None:
    assert _seconds(name, {name: value}) == default


@pytest.mark.parametrize(("name", "default", "minimum"), THRESHOLDS)
def test_a_whole_number_of_seconds(name: str, default: int, minimum: int) -> None:
    assert _seconds(name, {name: str(minimum)}) == minimum
    assert _seconds(name, {name: " 5000 "}) == 5000
    assert _seconds(name, {name: "86400"}) == 86400


@pytest.mark.parametrize(("name", "default", "minimum"), THRESHOLDS)
def test_a_bad_value_stops_startup_without_echoing_it(
    name: str, default: int, minimum: int
) -> None:
    for value in ["0", str(minimum - 1), "86401", "1h", "1.5", "seven-MARKER"]:
        result = _run(["manage.py", "check"], {**LOCAL_DEBUG, name: value})

        assert result.returncode != 0, value
        assert "ImproperlyConfigured" in result.stderr
        assert name in result.stderr
        assert f"={value}" not in result.stderr
        assert "MARKER" not in result.stderr
