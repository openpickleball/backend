"""``RATING_CHANGE_EMAILS_ENABLED`` (#58, ADR 0145).

Unset, it is on with DEBUG on and off otherwise: the Privacy Policy must
list the rating change email before production sends one.
"""

from config.tests.test_settings import LOCAL_DEBUG, PRODUCTION_LIKE, _run

NAME = "RATING_CHANGE_EMAILS_ENABLED"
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


def test_debug_prints_the_emails_to_the_console() -> None:
    # So the default above sends no real email from local development.
    result = _run(
        ["-c", "from django.conf import settings; print(settings.EMAIL_BACKEND)"],
        LOCAL_DEBUG,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "django.core.mail.backends.console.EmailBackend"


def test_a_bad_value_stops_startup_without_echoing_it() -> None:
    result = _run(["-c", PRINT], {**LOCAL_DEBUG, NAME: "made-up-value"})

    assert result.returncode != 0
    assert NAME in result.stderr
    assert "made-up-value" not in result.stderr
