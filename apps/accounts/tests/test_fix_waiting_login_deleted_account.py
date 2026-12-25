"""A login waiting at the MFA step whose Account is gone is refused like a
login that never began, not with a server error (#801).

The Account can go before the code arrives, or while the code's request
waits for the Account's row lock. Made-up data only.
"""

from typing import TYPE_CHECKING, Any

import pytest
from allauth.account.internal.stagekit import LOGIN_SESSION_KEY
from django.contrib.auth import get_user_model

from apps.accounts import mfa_views
from apps.accounts.tests.factories import enroll_totp, totp_code
from apps.accounts.tests.headless import APP, BROWSER, HeadlessSession
from apps.accounts.tests.passkey_flows import (
    AUTHENTICATE_PATH,
    added,
    new_passkey,
    request_options,
    use_passkey_settings,
    verified_account,
)

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

pytestmark = pytest.mark.django_db

CODE_PATH = "auth/2fa/authenticate"


@pytest.fixture(autouse=True)
def _passkey_settings(settings: Any) -> None:
    use_passkey_settings(settings)


@pytest.fixture(autouse=True)
def _no_audit_events(monkeypatch: pytest.MonkeyPatch) -> None:
    """An Audit Event protects its Account's row, so record none here."""
    monkeypatch.setattr(mfa_views, "record_mfa_change", lambda *args: None)


@pytest.fixture(params=[BROWSER, APP], ids=["browser", "app"])
def base(request: pytest.FixtureRequest) -> str:
    return str(request.param)


def _waiting(base: str, account: "_User") -> HeadlessSession:
    session = HeadlessSession(base)
    assert session.login(account.email).status_code == 401
    assert LOGIN_SESSION_KEY in session.store()
    return session


def _code_step(base: str) -> tuple["_User", HeadlessSession, str, dict[str, Any]]:
    account = verified_account()
    secret = enroll_totp(account).secret
    return account, _waiting(base, account), CODE_PATH, {"code": totp_code(secret)}


def _passkey_step(base: str) -> tuple["_User", HeadlessSession, str, dict[str, Any]]:
    account = verified_account()
    passkey = new_passkey()
    added(BROWSER, account, passkey)
    session = _waiting(base, account)
    credential = passkey.sign_in(request_options(session, AUTHENTICATE_PATH))
    return account, session, AUTHENTICATE_PATH, {"credential": credential}


STEPS = pytest.mark.parametrize(
    "step", [_code_step, _passkey_step], ids=["code", "passkey"]
)


def _delete(pk: int) -> None:
    get_user_model().objects.filter(pk=pk).delete()
    assert not get_user_model().objects.filter(pk=pk).exists()


def _assert_refused(session: HeadlessSession, response: Any) -> None:
    assert response.status_code == 401, response.content
    flows = response.json()["data"]["flows"]
    assert not any(flow.get("is_pending") for flow in flows)
    assert LOGIN_SESSION_KEY not in session.store()


@STEPS
def test_an_account_gone_before_the_request_is_refused(base: str, step: Any) -> None:
    account, session, path, body = step(base)
    _delete(account.pk)

    response = session.post(path, body)

    _assert_refused(session, response)


@STEPS
def test_an_account_gone_while_the_request_waits_is_refused(
    base: str, step: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    account, session, path, body = step(base)
    # The delete commits before the lock is granted, so nothing is locked.
    monkeypatch.setattr(mfa_views, "_lock_account", _delete)

    response = session.post(path, body)

    assert not get_user_model().objects.filter(pk=account.pk).exists()
    _assert_refused(session, response)
