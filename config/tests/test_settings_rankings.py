"""Player ranking settings (#259, ADR 0074).

``RANKING_PAGE_SIZE``, ``RANKING_DEPTH``, and ``RANKING_AREA_MINIMUM``
are whole numbers from 1 to 1,000,000. Unset or empty gives 25, 100, and
5. The page size may not pass the depth, or every request without a
limit would be refused. A bad value stops startup, naming the variable,
never echoing the value. The two ranking throttle rates are checked with
the other rates in ``test_settings_throttle.py``.
"""

import json

import pytest

from config.tests.test_settings import LOCAL_DEBUG, _run

DEFAULTS = {"RANKING_PAGE_SIZE": 25, "RANKING_DEPTH": 100, "RANKING_AREA_MINIMUM": 5}
PRINT = f"""
import json
import django
from django.conf import settings
django.setup()
print(json.dumps({{name: getattr(settings, name) for name in {tuple(DEFAULTS)!r}}}))
"""


def _loaded(env: dict[str, str]) -> dict[str, int]:
    result = _run(["-c", PRINT], {**LOCAL_DEBUG, **env})
    assert result.returncode == 0, result.stderr
    loaded: dict[str, int] = json.loads(result.stdout)
    return loaded


def test_unset_gives_the_defaults() -> None:
    assert _loaded({}) == DEFAULTS


def test_whole_numbers_are_read() -> None:
    assert _loaded(
        {
            "RANKING_PAGE_SIZE": "10",
            "RANKING_DEPTH": " 50 ",
            "RANKING_AREA_MINIMUM": "3",
        }
    ) == {"RANKING_PAGE_SIZE": 10, "RANKING_DEPTH": 50, "RANKING_AREA_MINIMUM": 3}


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("RANKING_PAGE_SIZE", "0"),
        ("RANKING_DEPTH", "deep-MARKER"),
        ("RANKING_AREA_MINIMUM", "1000001"),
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


def test_a_page_size_past_the_depth_stops_startup() -> None:
    result = _run(
        ["manage.py", "check"],
        {**LOCAL_DEBUG, "RANKING_PAGE_SIZE": "30", "RANKING_DEPTH": "20"},
    )

    assert result.returncode != 0
    assert "RANKING_PAGE_SIZE must be at most RANKING_DEPTH." in result.stderr
