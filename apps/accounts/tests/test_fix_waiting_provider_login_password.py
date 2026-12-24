"""A provider login that waits at the MFA step holds no password hash in
the session (#177, ADR 0151).

allauth keeps the whole login there, with every field of the Account, so
the encoded password was copied into the session. Made-up data only.
"""

import json

import pytest
from allauth.account.models import EmailAddress
from allauth.socialaccount.adapter import get_adapter
from allauth.socialaccount.models import SocialAccount

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory, enroll_totp, totp_code
from apps.accounts.tests.headless import (
    BROWSER,
    NEW_PASSWORD,
    PASSWORD,
    HeadlessSession,
)
from apps.accounts.tests.social import PROVIDER_UID, provider_login

pytestmark = pytest.mark.django_db

EMAIL = "waiting.provider@example.org"


def _account() -> User:
    account: User = UserFactory.create(email=EMAIL, password=PASSWORD)
    EmailAddress.objects.create(user=account, email=EMAIL, primary=True, verified=True)
    SocialAccount.objects.create(user=account, provider="dummy", uid=str(PROVIDER_UID))
    return account


def test_a_waiting_provider_login_holds_no_password_hash_and_finishes() -> None:
    account = _account()
    secret = enroll_totp(account).secret
    encoded = account.password
    session = HeadlessSession(BROWSER)

    provider_login(session)

    held = json.dumps(dict(session.store().items()), default=str)
    assert str(PROVIDER_UID) in held
    assert encoded not in held
    assert '"password"' not in held

    answer = session.post("auth/2fa/authenticate", {"code": totp_code(secret)})

    assert answer.status_code == 200
    account.refresh_from_db()
    assert account.password == encoded
    assert account.check_password(PASSWORD)


def test_a_restored_account_reads_the_stored_password() -> None:
    account = _account()
    adapter = get_adapter()

    restored = adapter.deserialize_instance(User, adapter.serialize_instance(account))
    account.set_password(NEW_PASSWORD)
    account.save()
    restored.save()

    account.refresh_from_db()
    assert account.check_password(NEW_PASSWORD)


def test_a_new_accounts_password_stays_the_fields_default() -> None:
    adapter = get_adapter()

    restored = adapter.deserialize_instance(
        User, adapter.serialize_instance(User(email=EMAIL))
    )

    assert restored.pk is None
    assert restored.password == ""
