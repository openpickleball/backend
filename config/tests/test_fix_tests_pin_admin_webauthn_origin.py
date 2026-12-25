"""Tests run with ``ADMIN_WEBAUTHN_ORIGIN`` empty whatever .env says (issue
#466).

A developer may set it to try a passkey in the local admin, as .env.example
says. The tests of the default, where the admin takes only codes, then
failed. Both sets of test overrides pin it empty, and a test that needs an
origin sets one. Made-up values only.
"""

from config.test_runner import _TEST_OVERRIDES
from config.tests.test_settings import LOCAL_DEBUG, _run

NAME = "ADMIN_WEBAUTHN_ORIGIN"
PRINT = f"import config.settings_test as s; print(repr(s.{NAME}))"


def test_the_test_runner_pins_it_empty() -> None:
    assert _TEST_OVERRIDES.get(NAME) == ""


def test_an_origin_in_the_environment_does_not_reach_pytest() -> None:
    result = _run(["-c", PRINT], {**LOCAL_DEBUG, NAME: "http://localhost:8000"})

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "''"
