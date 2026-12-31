"""The daily email budget settings (#37, ADR 0127).

EMAIL_DAILY_BUDGET, EMAIL_DIGEST_RESERVE, EMAIL_BUDGET_WARNING_PERCENT, and
EMAIL_MONTHLY_BUDGET (#955) come from the environment. A bad value stops startup, naming the variable
and never echoing the value.
"""

import json

import pytest

from config.tests.test_settings import LOCAL_DEBUG, _run

PRINT_BUDGET = """
import json
import django
from django.conf import settings
django.setup()
print(json.dumps([
    settings.EMAIL_DAILY_BUDGET,
    settings.EMAIL_DIGEST_RESERVE,
    settings.EMAIL_BUDGET_WARNING_PERCENT,
    settings.EMAIL_MONTHLY_BUDGET,
]))
"""


def _values(env: dict[str, str]) -> list[int]:
    result = _run(["-c", PRINT_BUDGET], {**LOCAL_DEBUG, **env})
    assert result.returncode == 0, result.stderr
    values: list[int] = json.loads(result.stdout)
    return values


def test_the_defaults() -> None:
    assert _values({}) == [100, 20, 80, 3000]


def test_values_from_the_environment() -> None:
    env = {
        "EMAIL_DAILY_BUDGET": "3000",
        "EMAIL_DIGEST_RESERVE": "0",
        "EMAIL_BUDGET_WARNING_PERCENT": "100",
        "EMAIL_MONTHLY_BUDGET": "50000",
    }
    assert _values(env) == [3000, 0, 100, 50000]


@pytest.mark.parametrize(
    ("name", "value", "extra"),
    [
        ("EMAIL_DAILY_BUDGET", "0", {}),
        ("EMAIL_DAILY_BUDGET", "-5", {}),
        ("EMAIL_DAILY_BUDGET", "ten", {}),
        ("EMAIL_DAILY_BUDGET", "9" * 5000, {}),
        ("EMAIL_DIGEST_RESERVE", "-1", {}),
        ("EMAIL_DIGEST_RESERVE", "100", {}),
        ("EMAIL_DIGEST_RESERVE", "7", {"EMAIL_DAILY_BUDGET": "5"}),
        ("EMAIL_DIGEST_RESERVE", "1.5", {}),
        ("EMAIL_BUDGET_WARNING_PERCENT", "0", {}),
        ("EMAIL_BUDGET_WARNING_PERCENT", "101", {}),
        ("EMAIL_BUDGET_WARNING_PERCENT", "eighty", {}),
        ("EMAIL_MONTHLY_BUDGET", "0", {}),
        ("EMAIL_MONTHLY_BUDGET", "many", {}),
    ],
)
def test_a_bad_value_stops_startup(
    name: str, value: str, extra: dict[str, str]
) -> None:
    result = _run(["manage.py", "check"], {**LOCAL_DEBUG, **extra, name: value})

    assert result.returncode != 0
    assert "ImproperlyConfigured" in result.stderr
    assert name in result.stderr
    assert f"={value}" not in result.stderr
    assert "ValueError" not in result.stderr
