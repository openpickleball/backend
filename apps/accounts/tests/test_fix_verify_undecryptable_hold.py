"""A stored hold no key decrypts never fails verification (#476 review).

Reading the row decrypts it. When no key in ``FIELD_ENCRYPTION_KEYS``
can, the verification still succeeds, the row stays, and one warning
names only the Account's row id and the error class. Made-up data only.
"""

import logging
from collections.abc import Iterator

import pytest
from allauth.account.models import EmailAddress
from cryptography.fernet import Fernet
from django.core.cache import cache
from django.test import override_settings

from apps.accounts.tests.headless import (
    APP,
    VERIFY_PREFIX,
    HeadlessSession,
    key_from_link,
    link_in_last_mail,
)
from apps.players.models import Player, SignupHold

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.usefixtures("commit_after_each_request"),
]


@pytest.fixture(autouse=True)
def _clear_rate_limits() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


def test_an_undecryptable_hold_keeps_verification_working(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with override_settings(FIELD_ENCRYPTION_KEYS=[Fernet.generate_key().decode()]):
        assert HeadlessSession(APP).signup().status_code == 401
    key = key_from_link(link_in_last_mail(VERIFY_PREFIX), VERIFY_PREFIX)

    with (
        override_settings(FIELD_ENCRYPTION_KEYS=[Fernet.generate_key().decode()]),
        caplog.at_level(logging.WARNING, logger="apps.players.signup"),
    ):
        response = HeadlessSession(APP).post("auth/email/verify", {"key": key})

    assert response.status_code == 401
    assert EmailAddress.objects.get().verified
    assert not Player.objects.exists()
    assert SignupHold.objects.count() == 1
    records = [r for r in caplog.records if r.name == "apps.players.signup"]
    assert len(records) == 1
    assert "DecryptionError" in records[0].getMessage()
