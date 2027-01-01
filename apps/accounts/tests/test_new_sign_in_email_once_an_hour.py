"""Many sign-ins from new devices at once make one email (ADR 0047).

The first sends the new sign-in email at once; the others within the hour
send none of their own. Another Account has its own hour. Made-up data
only.
"""

from collections.abc import Iterator
from typing import Any

import pytest
from allauth.account.models import EmailAddress
from django.core import mail
from django.core.cache import cache

from apps.accounts.devices import DEVICE_TOKEN_HEADER
from apps.accounts.tests.factories import UserFactory
from apps.accounts.tests.headless import APP, BROWSER, PASSWORD, HeadlessSession

pytestmark = pytest.mark.django_db

SIGN_INS = 6


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    """allauth's sign-in limits use the cache; each test stays within them."""
    cache.clear()
    yield
    cache.clear()


def _account(email: str) -> Any:
    account = UserFactory.create(email=email, password=PASSWORD)
    EmailAddress.objects.create(user=account, email=email, primary=True, verified=True)
    return account


def _sign_in(email: str, base: str) -> Any:
    """Sign in from a browser or app that has no device marker."""
    session = HeadlessSession(base)
    return session.client.post(
        f"{base}/auth/login",
        {"email": email, "password": PASSWORD},
        content_type="application/json",
        headers=session._headers(),
    )


def _sent(email: str) -> int:
    """The new sign-in emails to ``email``: a request's email is sent when
    it returns."""
    return sum(
        message.to == [email] and "New sign-in" in str(message.subject)
        for message in mail.outbox
    )


@pytest.mark.parametrize("base", [BROWSER, APP], ids=["browser", "app"])
def test_many_sign_ins_from_new_devices_send_one_email(base: str) -> None:
    email = "many.sign.ins@example.org"
    _account(email)
    # An Account's first sign-in sends nothing.
    assert _sign_in(email, base).status_code == 200
    assert _sent(email) == 0

    responses = [_sign_in(email, base) for _ in range(SIGN_INS)]

    assert {response.status_code for response in responses} == {200}
    if base == APP:
        assert all(DEVICE_TOKEN_HEADER in response.headers for response in responses)
    assert _sent(email) == 1


def test_another_accounts_sign_in_sends_its_own_email() -> None:
    for email in ("one.player@example.org", "two.player@example.org"):
        _account(email)
        for _ in range(3):
            assert _sign_in(email, BROWSER).status_code == 200

    assert _sent("one.player@example.org") == 1
    assert _sent("two.player@example.org") == 1
