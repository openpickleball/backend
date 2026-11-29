"""The settings of the Organizer evidence checks (#373).

The DNS lookup's timeout and lifetime are fixed in ``config/settings.py``,
never read from the environment, like the outbound HTTP client's: no
deployment setting can make a lookup wait longer. Settings are read once
at import, so the environment case starts a fresh Python process.
"""

import json
import subprocess
import sys

from django.conf import settings

from config.tests.test_settings import BASE_DIR, LOCAL_DEBUG, _env

DNS_SETTINGS = (
    "ORGANIZER_CHECK_DNS_TIMEOUT_SECONDS",
    "ORGANIZER_CHECK_DNS_LIFETIME_SECONDS",
)

PRINT_DNS_SETTINGS = f"""
import json
import django
from django.conf import settings
django.setup()
print(json.dumps({{name: getattr(settings, name) for name in {DNS_SETTINGS!r}}}))
"""


def test_dns_timeout_and_lifetime_defaults() -> None:
    assert settings.ORGANIZER_CHECK_DNS_TIMEOUT_SECONDS == 3
    assert settings.ORGANIZER_CHECK_DNS_LIFETIME_SECONDS == 6


def test_dns_settings_are_never_read_from_the_environment() -> None:
    env = _env(LOCAL_DEBUG)
    for name in DNS_SETTINGS:
        env[name] = "600"
    result = subprocess.run(
        [sys.executable, "-c", PRINT_DNS_SETTINGS],
        cwd=BASE_DIR,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )

    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {
        "ORGANIZER_CHECK_DNS_TIMEOUT_SECONDS": 3,
        "ORGANIZER_CHECK_DNS_LIFETIME_SECONDS": 6,
    }


def test_the_check_throttle_defaults_to_five_an_hour() -> None:
    assert settings.API_ORGANIZER_VERIFICATION_CHECK_THROTTLE_PER_HOUR == 5
