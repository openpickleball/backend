"""Which waiting logins go on when an Account is deleted (#882).

Before 65.23, allauth never ended a login whose Account was gone, and
OPEN's check ended the ones at the MFA step. Now allauth ends them at any
step, and OPEN keeps the ones that wait for their email
(``settle_waiting_login``, #974). The same logins go on. Made-up data
only.
"""

from typing import Any

import pytest
from allauth.account.internal.stagekit import LOGIN_SESSION_KEY
from django.contrib.auth import get_user_model

from apps.accounts.tests.factories import enroll_totp, totp_code
from apps.accounts.tests.headless import APP, BROWSER, HeadlessSession
from apps.accounts.tests.passkey_flows import verified_account

pytestmark = pytest.mark.django_db

CODE_PATH = "auth/2fa/authenticate"


@pytest.fixture(params=[BROWSER, APP], ids=["browser", "app"])
def base(request: pytest.FixtureRequest) -> str:
    return str(request.param)


def _pending(response: Any) -> list[dict[str, Any]]:
    assert response.status_code == 401, response.content
    return [flow for flow in response.json()["data"]["flows"] if flow.get("is_pending")]


def test_a_login_whose_account_exists_still_waits_and_signs_in(base: str) -> None:
    account = verified_account()
    secret = enroll_totp(account).secret
    session = HeadlessSession(base)
    waiting = _pending(session.login(account.email))
    assert [flow["id"] for flow in waiting] == ["mfa_authenticate"]
    assert "totp" in waiting[0]["types"]

    assert _pending(session.get("auth/session")) == waiting

    response = session.post(CODE_PATH, {"code": totp_code(secret)})
    assert response.status_code == 200, response.content
    assert session.get("auth/session").status_code == 200


def test_the_client_can_log_in_again_after_its_waiting_login_ended(base: str) -> None:
    gone = verified_account()
    enroll_totp(gone)
    session = HeadlessSession(base)
    session.login(gone.email)
    get_user_model().objects.filter(pk=gone.pk).delete()
    assert _pending(session.get("auth/session")) == []

    other = verified_account()
    secret = enroll_totp(other).secret
    assert [f["id"] for f in _pending(session.login(other.email))] == [
        "mfa_authenticate"
    ]
    response = session.post(CODE_PATH, {"code": totp_code(secret)})

    assert response.status_code == 200, response.content


def test_a_sign_up_with_a_taken_address_still_waits_for_its_email(base: str) -> None:
    taken = verified_account()
    session = HeadlessSession(base)
    assert [f["id"] for f in _pending(session.signup(taken.email))] == ["verify_email"]
    assert session.store()[LOGIN_SESSION_KEY]["user_pk"] is None

    waiting = _pending(session.get("auth/session"))

    assert [flow["id"] for flow in waiting] == ["verify_email"]


def test_a_sign_up_whose_account_is_gone_still_waits_for_its_email(base: str) -> None:
    session = HeadlessSession(base)
    assert [f["id"] for f in _pending(session.signup())] == ["verify_email"]
    assert session.store()[LOGIN_SESSION_KEY]["user_pk"] is not None
    get_user_model().objects.all().delete()

    waiting = _pending(session.get("auth/session"))

    assert [flow["id"] for flow in waiting] == ["verify_email"]
