"""Provider login (#176, ADR 0151): only a provider account already
connected to an Account signs in to it. An address never does. Made-up
data only.
"""

from typing import Any

import pytest
from allauth.account.models import EmailAddress
from allauth.socialaccount.models import SocialAccount

from apps.accounts.tests.factories import UserFactory, enroll_totp, totp_code
from apps.accounts.tests.headless import BROWSER, HeadlessSession
from apps.accounts.tests.social import (
    CALLBACK_URL,
    PROVIDER_UID,
    pending_flow,
    provider_answers,
    provider_login,
    redirect_to_provider,
)
from apps.audit.models import AuditEvent

pytestmark = pytest.mark.django_db

EMAIL = "connected.player@example.org"


def _account(email: str = EMAIL, **kwargs: Any) -> Any:
    account = UserFactory.create(email=email, **kwargs)
    EmailAddress.objects.create(user=account, email=email, primary=True, verified=True)
    return account


def _connect(account: Any, uid: int = PROVIDER_UID) -> SocialAccount:
    return SocialAccount.objects.create(user=account, provider="dummy", uid=str(uid))


def _signed_in_as(session: HeadlessSession) -> Any:
    response = session.get("auth/session")
    if response.status_code != 200:
        return None
    return response.json()["data"]["user"]["email"]


def test_a_connected_provider_account_signs_in() -> None:
    account = _account()
    _connect(account)
    session = HeadlessSession(BROWSER)

    response = provider_login(session, email="any.address@example.org")

    assert response.status_code == 302
    assert response["Location"] == CALLBACK_URL
    assert _signed_in_as(session) == EMAIL
    stored = SocialAccount.objects.get(user=account)
    assert stored.extra_data == {}
    # A login is not a connect or signup.
    assert not AuditEvent.objects.filter(action__startswith="social.").exists()


def test_a_later_login_keeps_extra_data_empty() -> None:
    account = _account()
    social = _connect(account)
    SocialAccount.objects.filter(pk=social.pk).update(extra_data={"name": "Old"})

    provider_login(HeadlessSession(BROWSER), email=EMAIL, verified=True)

    social.refresh_from_db()
    assert social.extra_data == {}


def test_an_account_with_mfa_still_passes_the_mfa_stage() -> None:
    account = _account()
    secret = enroll_totp(account).secret
    _connect(account)
    session = HeadlessSession(BROWSER)

    provider_login(session)

    flow = pending_flow(session)
    assert flow is not None
    assert flow["id"] == "mfa_authenticate"
    assert _signed_in_as(session) is None

    passed = session.post("auth/2fa/authenticate", {"code": totp_code(secret)})

    assert passed.status_code == 200, passed.json()
    assert _signed_in_as(session) == EMAIL


@pytest.mark.parametrize("verified", [True, False])
def test_a_matching_address_never_signs_in_or_connects(verified: bool) -> None:
    account = _account()
    session = HeadlessSession(BROWSER)

    response = provider_login(session, email=EMAIL, verified=verified)

    assert response.status_code == 302
    assert _signed_in_as(session) is None
    flow = pending_flow(session)
    assert flow is not None
    assert flow["id"] == "provider_signup"
    assert not SocialAccount.objects.filter(user=account).exists()


def test_an_inactive_account_does_not_sign_in() -> None:
    account = _account(is_active=False)
    _connect(account)
    session = HeadlessSession(BROWSER)

    response = provider_login(session)

    assert _signed_in_as(session) is None
    assert response.status_code == 302


def test_a_provider_answer_without_a_started_login_is_refused() -> None:
    session = HeadlessSession(BROWSER)
    account = _account()
    _connect(account)
    started = redirect_to_provider(session)
    other = HeadlessSession(BROWSER)

    # The state belongs to the first session: the second has none.
    response = provider_answers(other, started["Location"])

    # The dummy provider refuses an unknown state with 403 (allauth's
    # PermissionDenied); nothing signs in either way.
    assert response.status_code == 403
    assert _signed_in_as(other) is None
    assert _signed_in_as(session) is None
