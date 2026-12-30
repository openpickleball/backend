"""Which outside services OPEN uses (#820). Made-up values only."""

from typing import Any

import pytest

from config import service_calls
from config.service_calls import Service


@pytest.mark.parametrize(
    ("backend", "on"),
    [
        ("anymail.backends.resend.EmailBackend", True),
        ("django.core.mail.backends.console.EmailBackend", False),
        ("anymail.backends.amazon_ses.EmailBackend", False),
    ],
)
def test_email_is_on_with_resend(settings: Any, backend: str, on: bool) -> None:
    settings.EMAIL_BACKEND = backend

    assert service_calls.is_on(Service.EMAIL) is on


@pytest.mark.parametrize(
    ("backend", "on"),
    [
        ("storages.backends.s3.S3Storage", True),
        ("django.core.files.storage.FileSystemStorage", False),
        ("apps.players.storage.UnavailableStorage", False),
    ],
)
def test_pictures_are_on_with_a_bucket(settings: Any, backend: str, on: bool) -> None:
    settings.STORAGES = {**settings.STORAGES, "profile_pictures": {"BACKEND": backend}}

    assert service_calls.is_on(Service.PICTURES) is on


@pytest.mark.parametrize("key", ["", "made-up"])
def test_push_is_on_with_a_key(settings: Any, key: str) -> None:
    settings.VAPID_PRIVATE_KEY = key
    settings.VAPID_SUBJECT = "mailto:push@example.org"

    assert service_calls.is_on(Service.PUSH) is bool(key)


@pytest.mark.parametrize("on", [False, True])
def test_the_status_checks_are_on_with_their_alert(settings: Any, on: bool) -> None:
    settings.STATUS_CHECKS_ALERT_ENABLED = on

    assert service_calls.is_on(Service.STATUS_CHECKS) is on


def test_the_password_check_is_always_on() -> None:
    assert service_calls.is_on(Service.PASSWORDS)
