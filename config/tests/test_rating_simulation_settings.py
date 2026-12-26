"""``RATING_SIMULATIONS_ENABLED`` (#736, ADR 0160).

Unset, it is on with DEBUG on and off otherwise, and it is off in tests: a
published Privacy Policy must describe score simulations before production
answers one.
"""

from django.conf import settings

from config.test_runner import _TEST_OVERRIDES
from config.tests.test_settings import LOCAL_DEBUG, PRODUCTION_LIKE, _run

NAME = "RATING_SIMULATIONS_ENABLED"
PRINT = f"from django.conf import settings; print(settings.{NAME})"


def _value(env: dict[str, str]) -> str:
    result = _run(["-c", PRINT], env)
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


def test_unset_it_is_on_with_debug_on() -> None:
    # Developers see finished features (#840).
    assert _value(LOCAL_DEBUG) == "True"
    assert _value({**LOCAL_DEBUG, NAME: ""}) == "True"
    assert _value({**LOCAL_DEBUG, NAME: "false"}) == "False"


def test_unset_it_is_off_with_debug_off() -> None:
    assert _value(PRODUCTION_LIKE) == "False"
    assert _value({**PRODUCTION_LIKE, NAME: ""}) == "False"
    assert _value({**PRODUCTION_LIKE, NAME: "true"}) == "True"


def test_a_bad_value_stops_startup_without_echoing_it() -> None:
    result = _run(["-c", PRINT], {**LOCAL_DEBUG, NAME: "made-up-value"})

    assert result.returncode != 0
    assert NAME in result.stderr
    assert "made-up-value" not in result.stderr


def test_tests_run_with_it_off_whatever_the_environment_says() -> None:
    assert _TEST_OVERRIDES[NAME] is False
    assert settings.RATING_SIMULATIONS_ENABLED is False
