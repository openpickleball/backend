"""Refusals of a provider callback that kept part of the login, or
answered 500 (#177, ADR 0151).

allauth answers a login to an inactive Account with a response, not an
exception, so OPEN committed what it had done by then: the browser was
signed out, or lost its login that waited for a second factor. And two
Accounts that connected the same provider account at once both found it
free, so the second insert broke the unique constraint. Made-up data only.
"""

from collections.abc import Iterator
from typing import Any

import pytest
from allauth.socialaccount.models import SocialAccount
from allauth.socialaccount.signals import social_account_added
from allauth.usersessions.models import UserSession
from django.conf import settings as django_settings

from apps.accounts.models import User
from apps.accounts.tests.factories import enroll_totp, totp_code
from apps.accounts.tests.google import (
    GOOGLE_SUB,
    FakeGoogle,
    come_back,
    start,
    turn_google_on,
)
from apps.accounts.tests.headless import BROWSER, HeadlessSession
from apps.accounts.tests.social import CALLBACK_URL, error_of
from apps.accounts.tests.social_overlap import (
    EMAIL,
    OtherRequest,
    is_signed_in,
    remove_audit_rows,
    signed_in,
    verified_player,
)
from apps.audit.models import AuditAction, AuditEvent
from apps.notifications.models import PushSubscription

pytestmark = pytest.mark.django_db(transaction=True)

INACTIVE_EMAIL = "no.longer.active@example.org"
SECOND_EMAIL = "second.to.connect@example.org"


@pytest.fixture(autouse=True)
def _audit_rows_removed(transactional_db: None) -> Iterator[None]:
    yield
    remove_audit_rows()


@pytest.fixture(autouse=True)
def fake_google(settings: Any, monkeypatch: pytest.MonkeyPatch) -> FakeGoogle:
    settings.MFA_TOTP_TOLERANCE = 1
    return turn_google_on(settings, monkeypatch)


def _connected_to_an_inactive_account() -> dict[str, Any]:
    """The provider account's row, whose Account may not sign in."""
    account = verified_player(INACTIVE_EMAIL, is_active=False)
    SocialAccount.objects.create(user=account, provider="google", uid=GOOGLE_SUB)
    return dict(SocialAccount.objects.values().get())


def _assert_unknown(response: Any) -> None:
    """allauth's own answer: at the page the login began with."""
    assert response.status_code == 302
    assert response["Location"] == f"{CALLBACK_URL}?error=unknown&error_process=login"
    assert django_settings.SESSION_COOKIE_NAME not in response.cookies


def test_a_login_to_an_inactive_account_leaves_the_browser_signed_in() -> None:
    row = _connected_to_an_inactive_account()
    account = verified_player()
    session = signed_in()
    key = session.client.session.session_key
    device = UserSession.objects.get(session_key=key)
    PushSubscription.objects.create(
        account=account,
        session=device,
        endpoint="https://push.example.org/made-up",
        endpoint_hash="made-up-hash",
        p256dh="made-up-key",
        auth="made-up-secret",
    )

    response = come_back(session, start(session)["state"])

    _assert_unknown(response)
    signed_in_as = session.get("auth/session").json()["data"]["user"]["email"]
    assert signed_in_as == EMAIL
    assert session.client.session.session_key == key
    assert UserSession.objects.filter(pk=device.pk).exists()
    assert PushSubscription.objects.filter(session=device).exists()
    assert SocialAccount.objects.values().get() == row


def test_a_login_to_an_inactive_account_keeps_the_login_that_waits() -> None:
    row = _connected_to_an_inactive_account()
    secret = enroll_totp(verified_player()).secret
    session = HeadlessSession(BROWSER)
    assert session.login(EMAIL).status_code == 401

    response = come_back(session, start(session)["state"])

    _assert_unknown(response)
    assert SocialAccount.objects.values().get() == row
    code = session.post("auth/2fa/authenticate", {"code": totp_code(secret)})
    assert code.status_code == 200, code.content
    assert is_signed_in(session)


def test_the_second_of_two_accounts_connecting_one_provider_account_is_refused() -> (
    None
):
    first_account = verified_player()
    verified_player(SECOND_EMAIL)
    first, second = signed_in(), signed_in(SECOND_EMAIL)
    states = [start(session, process="connect")["state"] for session in (first, second)]
    connect_second = OtherRequest(lambda: come_back(second, states[1]))
    started: list[User] = []

    def connect_the_other_before_the_commit(sociallogin: Any, **kwargs: Any) -> None:
        """The first has inserted the row and not committed: the second
        finds no owner, and its insert waits for the first."""
        if not started:
            started.append(sociallogin.user)
            connect_second.run()

    social_account_added.connect(connect_the_other_before_the_commit)
    try:
        response = come_back(first, states[0])
        refused = connect_second.result()
    finally:
        social_account_added.disconnect(connect_the_other_before_the_commit)

    assert connect_second.waited
    assert error_of(response) is None
    assert error_of(refused) == "connected_other"
    assert SocialAccount.objects.get().user_id == first_account.pk
    connects = AuditEvent.objects.filter(action=AuditAction.SOCIAL_CONNECT)
    assert [event.actor_user_id for event in connects] == [first_account.pk]
    assert is_signed_in(second)
