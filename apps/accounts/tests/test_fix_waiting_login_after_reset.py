"""A login waiting at the MFA step ends when the Account's password
changes (#801, ADR 0047).

Before 65.23, allauth kept a waiting login in the session with the
Account's id only, so a valid code finished it even when the password it
began with was reset meanwhile. Now allauth ends it too, and OPEN still
checks under the Account's lock. It must answer like a login that never began: no code
is used up, nothing is recorded, and the player can start again. Made-up
data only.
"""

from typing import Any

import pytest
from allauth.account.models import EmailAddress
from allauth.socialaccount.models import SocialAccount
from allauth.usersessions.models import UserSession
from django.test import Client
from django.urls import reverse

from apps.accounts.tests.factories import Enrollment, UserFactory, enroll_totp
from apps.accounts.tests.factories import totp_code as code_now
from apps.accounts.tests.headless import (
    APP,
    BROWSER,
    NEW_PASSWORD,
    PASSWORD,
    RESET_PREFIX,
    HeadlessSession,
    key_from_link,
    link_in_last_mail,
)
from apps.accounts.tests.social import pending_flow, provider_login
from apps.audit.models import AuditAction, AuditEvent

pytestmark = pytest.mark.django_db

EMAIL = "waiting.player@example.org"
UID = 8181
CODE_PATH = "auth/2fa/authenticate"
BOTH_CLIENTS = pytest.mark.parametrize("base", [BROWSER, APP], ids=["browser", "app"])


@pytest.fixture
def account() -> Any:
    account = UserFactory.create(email=EMAIL, password=PASSWORD)
    EmailAddress.objects.create(user=account, email=EMAIL, primary=True, verified=True)
    return account


@pytest.fixture
def enrolled(account: Any) -> Enrollment:
    return enroll_totp(account)


def _waiting(base: str) -> HeadlessSession:
    """A client that sent the right password and waits at the MFA step."""
    session = HeadlessSession(base)
    assert session.login(EMAIL).status_code == 401
    assert _waits_for_a_code(session)
    return session


def _waits_for_a_code(session: HeadlessSession) -> bool:
    flow = pending_flow(session)
    return flow is not None and flow["id"] == "mfa_authenticate"


def _reset_elsewhere() -> None:
    """The mailbox owner resets the password from another client."""
    owner = HeadlessSession(BROWSER)
    asked = owner.post("auth/password/request", {"email": EMAIL})
    assert asked.status_code == 200
    key = key_from_link(link_in_last_mail(RESET_PREFIX), RESET_PREFIX)
    done = owner.post("auth/password/reset", {"key": key, "password": NEW_PASSWORD})
    assert done.status_code == 401


def _assert_refused(session: HeadlessSession, code: str) -> None:
    """``code`` signs nobody in, and the waiting login is gone."""
    response = session.post(CODE_PATH, {"code": code})

    assert response.status_code == 401, response.content
    flows = response.json()["data"]["flows"]
    assert not any(flow.get("is_pending") for flow in flows)
    assert session.get("auth/session").status_code == 401
    assert pending_flow(session) is None


def _mfa_changes() -> list[Any]:
    events = AuditEvent.objects.filter(action=AuditAction.MFA_CHANGE)
    return [event.after for event in events]


@BOTH_CLIENTS
def test_a_reset_refuses_a_waiting_password_login(
    base: str, account: Any, enrolled: Enrollment
) -> None:
    session = _waiting(base)
    code = code_now(enrolled.secret)
    _reset_elsewhere()

    _assert_refused(session, code)

    assert not UserSession.objects.filter(user=account).exists()
    # The same client starts again, and the refused code is still good.
    assert session.mfa_login(EMAIL, code, NEW_PASSWORD).status_code == 200
    assert session.get("auth/session").status_code == 200


@BOTH_CLIENTS
def test_a_refused_recovery_code_is_not_used_up(
    base: str, account: Any, enrolled: Enrollment
) -> None:
    session = _waiting(base)
    code = enrolled.recovery_codes[0]
    _reset_elsewhere()

    _assert_refused(session, code)

    assert _mfa_changes() == []
    assert session.mfa_login(EMAIL, code, NEW_PASSWORD).status_code == 200


def test_a_reset_refuses_a_waiting_provider_login(
    account: Any, enrolled: Enrollment
) -> None:
    SocialAccount.objects.create(user=account, provider="dummy", uid=str(UID))
    session = HeadlessSession(BROWSER)
    provider_login(session, uid=UID)
    assert _waits_for_a_code(session)
    code = code_now(enrolled.secret)
    _reset_elsewhere()

    _assert_refused(session, code)

    assert not UserSession.objects.filter(user=account).exists()
    assert session.mfa_login(EMAIL, code, NEW_PASSWORD).status_code == 200


@BOTH_CLIENTS
def test_a_signed_in_password_change_refuses_a_waiting_login(
    base: str, account: Any, enrolled: Enrollment
) -> None:
    session = _waiting(base)
    owner = HeadlessSession(BROWSER)
    signed_in = owner.mfa_login(EMAIL, enrolled.recovery_codes[0])
    assert signed_in.status_code == 200
    changed = owner.post(
        "account/password/change",
        {"current_password": PASSWORD, "new_password": NEW_PASSWORD},
    )
    assert changed.status_code == 200, changed.content

    _assert_refused(session, code_now(enrolled.secret))

    assert owner.get("auth/session").status_code == 200


@BOTH_CLIENTS
def test_a_password_set_in_the_admin_refuses_a_waiting_login(
    base: str, account: Any, enrolled: Enrollment, client: Client
) -> None:
    session = _waiting(base)
    client.force_login(UserFactory.create(is_staff=True, is_superuser=True))
    saved = client.post(
        reverse("admin:auth_user_password_change", args=[account.pk]),
        {
            "usable_password": "true",
            "password1": NEW_PASSWORD,
            "password2": NEW_PASSWORD,
        },
    )
    assert saved.status_code == 302

    _assert_refused(session, code_now(enrolled.secret))
