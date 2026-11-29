"""No log record carries a raw token (issue #28).

oauthlib logs the whole token response, raw access token included, at
DEBUG. Settings pin the ``oauthlib`` logger at INFO, so a DEBUG root
logger (or a Sentry logs setting) can never emit one.
"""

import base64
import logging
from collections.abc import Iterator

import pytest
from django.conf import settings
from django.test import Client

from apps.partners.tests.factories import approved_application

SECRET = "made-up-client-secret-for-tests-only"


@pytest.fixture
def debug_root() -> Iterator[None]:
    root = logging.getLogger()
    before = root.level
    root.setLevel(logging.DEBUG)
    yield
    root.setLevel(before)


def test_settings_pin_the_oauthlib_logger_at_info() -> None:
    assert settings.LOGGING["loggers"]["oauthlib"]["level"] == "INFO"
    assert settings.LOGGING["disable_existing_loggers"] is False


@pytest.mark.usefixtures("debug_root")
def test_a_debug_root_does_not_turn_on_oauthlib_debug() -> None:
    logger = logging.getLogger("oauthlib")

    assert logger.getEffectiveLevel() >= logging.INFO
    assert logger.isEnabledFor(logging.DEBUG) is False


@pytest.mark.django_db
def test_an_issued_token_is_never_logged(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    application = approved_application(client_secret=SECRET)
    pair = base64.b64encode(f"{application.client_id}:{SECRET}".encode()).decode()

    response = Client().post(
        "/oauth/token/",
        {"grant_type": "client_credentials", "scope": "ratings:read"},
        headers={"Authorization": f"Basic {pair}"},
    )

    assert response.status_code == 200
    raw = response.json()["access_token"]
    assert raw not in caplog.text
    assert SECRET not in caplog.text
