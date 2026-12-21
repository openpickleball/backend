"""``MATCH_PREDICTIONS_ENABLED`` (#261, ADR 0146).

Off unless set, in every environment, and off in tests: a published
Privacy Policy must describe match predictions before OPEN answers one.
"""

import pytest
from django.conf import settings

from config.test_runner import _TEST_OVERRIDES
from config.tests.test_settings import LOCAL_DEBUG, PRODUCTION_LIKE, _run

NAME = "MATCH_PREDICTIONS_ENABLED"
PRINT = f"from django.conf import settings; print(settings.{NAME})"


def _value(env: dict[str, str]) -> str:
    result = _run(["-c", PRINT], env)
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


@pytest.mark.parametrize("base", [LOCAL_DEBUG, PRODUCTION_LIKE], ids=["debug", "live"])
def test_it_is_off_unless_turned_on(base: dict[str, str]) -> None:
    assert _value(base) == "False"
    assert _value({**base, NAME: ""}) == "False"
    assert _value({**base, NAME: "true"}) == "True"


def test_a_bad_value_stops_startup_without_echoing_it() -> None:
    result = _run(["-c", PRINT], {**LOCAL_DEBUG, NAME: "made-up-value"})

    assert result.returncode != 0
    assert NAME in result.stderr
    assert "made-up-value" not in result.stderr


def test_tests_run_with_it_off_whatever_the_environment_says() -> None:
    assert _TEST_OVERRIDES[NAME] is False
    assert settings.MATCH_PREDICTIONS_ENABLED is False
