"""A password reset from a key disconnects every provider account, one
``social.disconnect`` event each, in the reset's transaction (#176,
decision 3, ADR 0151). Someone who knew the password could have
connected their own provider account, which signs in alone; the mailbox
owner's reset must lock them out. A signed-in password change keeps
them. Made-up data only.
"""

import json
from typing import Any

import pytest
from allauth.account.models import EmailAddress
from allauth.socialaccount.models import SocialAccount

from apps.accounts.tests.factories import UserFactory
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
from apps.accounts.tests.social import provider_login
from apps.audit.models import AuditAction, AuditEvent

pytestmark = pytest.mark.django_db

EMAIL = "resetting.player@example.org"
UIDS = ["5151", "6262"]


def _account(*, password: bool = True) -> Any:
    account = UserFactory.create(email=EMAIL, password=PASSWORD)
    if not password:
        account.set_unusable_password()
        account.save()
    EmailAddress.objects.create(user=account, email=EMAIL, primary=True, verified=True)
    for uid in UIDS:
        SocialAccount.objects.create(user=account, provider="dummy", uid=uid)
    return account


def _reset(base: str) -> Any:
    session = HeadlessSession(base)
    response = session.post("auth/password/request", {"email": EMAIL})
    assert response.status_code == 200
    key = key_from_link(link_in_last_mail(RESET_PREFIX), RESET_PREFIX)
    return session.post("auth/password/reset", {"key": key, "password": NEW_PASSWORD})


@pytest.mark.parametrize("base", [BROWSER, APP], ids=["browser", "app"])
def test_a_reset_disconnects_every_provider_account(base: str) -> None:
    account = _account()

    response = _reset(base)

    assert response.status_code == 401
    assert not SocialAccount.objects.filter(user=account).exists()
    events = AuditEvent.objects.filter(action=AuditAction.SOCIAL_DISCONNECT)
    assert events.count() == len(UIDS)
    for event in events:
        assert event.actor_user_id == account.pk
        assert event.after == {"provider": "dummy"}
        assert not any(uid in json.dumps(event.after) for uid in UIDS)
    session = HeadlessSession(BROWSER)
    provider_login(session, uid=int(UIDS[0]))
    assert session.get("auth/session").status_code != 200


def test_a_passwordless_accounts_first_password_by_reset_disconnects_too() -> None:
    account = _account(password=False)

    _reset(BROWSER)

    account.refresh_from_db()
    assert account.has_usable_password()
    assert not SocialAccount.objects.filter(user=account).exists()


def test_a_signed_in_password_change_keeps_the_provider_accounts() -> None:
    account = _account()
    session = HeadlessSession(BROWSER)
    assert session.login(EMAIL).status_code == 200

    changed = session.post(
        "account/password/change",
        {"current_password": PASSWORD, "new_password": NEW_PASSWORD},
    )

    assert changed.status_code == 200, changed.json()
    assert SocialAccount.objects.filter(user=account).count() == len(UIDS)
    assert not AuditEvent.objects.filter(action=AuditAction.SOCIAL_DISCONNECT).exists()
