"""A password reset keeps no provider account for a browser that signed in
with a passkey after a provider login it abandoned (#768, ADR 0151).

A provider login that stops at the second factor stays in allauth's
authentication records, and a passkey sign-in in the same browser keeps
them. The reset read the abandoned login as the one that signed the
session in. Made-up data only.
"""

from typing import TYPE_CHECKING, Any

import pytest
from allauth.socialaccount.models import SocialAccount

from apps.accounts.tests.headless import (
    BROWSER,
    NEW_PASSWORD,
    RESET_PREFIX,
    HeadlessSession,
    key_from_link,
    link_in_last_mail,
)
from apps.accounts.tests.passkey_flows import (
    AUTHENTICATE_PATH,
    LOGIN_PATH,
    added,
    new_passkey,
    request_options,
    use_passkey_settings,
    verified_account,
)
from apps.accounts.tests.social import provider_login

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

    from apps.accounts.tests.webauthn import SoftwarePasskey

pytestmark = pytest.mark.django_db

UID = 5151


@pytest.fixture(autouse=True)
def _passkey_settings(settings: Any) -> None:
    use_passkey_settings(settings)


def _passwordless_with_a_passkey() -> "tuple[_User, SoftwarePasskey]":
    account = verified_account()
    passkey = new_passkey()
    added(BROWSER, account, passkey)
    account.set_unusable_password()
    account.save()
    SocialAccount.objects.create(user=account, provider="dummy", uid=str(UID))
    return account, passkey


def _provider_login_at_the_second_factor() -> HeadlessSession:
    session = HeadlessSession(BROWSER)
    provider_login(session, uid=UID)
    assert session.get("auth/session").status_code == 401
    return session


def _sign_in(session: HeadlessSession, passkey: "SoftwarePasskey", path: str) -> None:
    credential = passkey.sign_in(request_options(session, path))
    response = session.post(path, {"credential": credential})
    assert response.status_code == 200, response.content


def _reset_from(session: HeadlessSession, account: "_User") -> None:
    asked = session.post("auth/password/request", {"email": account.email})
    assert asked.status_code == 200
    key = key_from_link(link_in_last_mail(RESET_PREFIX), RESET_PREFIX)
    response = session.post(
        "auth/password/reset", {"key": key, "password": NEW_PASSWORD}
    )
    assert response.status_code == 401


def test_a_passkey_sign_in_after_an_abandoned_provider_login_keeps_nothing() -> None:
    account, passkey = _passwordless_with_a_passkey()
    session = _provider_login_at_the_second_factor()
    _sign_in(session, passkey, LOGIN_PATH)

    _reset_from(session, account)

    assert not SocialAccount.objects.filter(user=account).exists()


def test_a_passkey_as_the_second_factor_keeps_the_provider_account() -> None:
    account, passkey = _passwordless_with_a_passkey()
    session = _provider_login_at_the_second_factor()
    _sign_in(session, passkey, AUTHENTICATE_PATH)

    _reset_from(session, account)

    assert SocialAccount.objects.filter(user=account, uid=str(UID)).exists()
