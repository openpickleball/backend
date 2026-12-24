"""A password reset keeps a staff member's passkeys (issue #466, ADR 0158).

A reset from a key removes a player's passkeys (ADR 0056). For an Account
with ``is_staff`` or ``is_superuser`` it keeps them, and the recovery
codes, as it keeps TOTP for everyone: with one passkey opening the admin,
whoever holds the mailbox could otherwise swap a staff member's only second
factor for their own. Every session still ends. It does not depend on
``ADMIN_WEBAUTHN_ORIGIN``. Made-up data only.
"""

from typing import TYPE_CHECKING, Any

import pytest
from allauth.mfa.models import Authenticator
from django.contrib.auth import get_user_model
from django.db import transaction

from apps.accounts.passkeys import remove_passkeys_after_reset
from apps.accounts.tests.headless import (
    APP,
    BROWSER,
    NEW_PASSWORD,
    RESET_PREFIX,
    HeadlessSession,
    key_from_link,
    link_in_last_mail,
)
from apps.accounts.tests.passkey_flows import (
    ADMIN_ORIGIN,
    AUTHENTICATE_PATH,
    LOGIN_PATH,
    added,
    changes,
    new_passkey,
    passkeys,
    send_passkey,
    stored_passkey,
    use_passkey_settings,
    verified_account,
)

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

pytestmark = pytest.mark.django_db

either_power = pytest.mark.parametrize("power", ["is_staff", "is_superuser"])


@pytest.fixture(autouse=True)
def _passkey_settings(settings: Any) -> None:
    use_passkey_settings(settings)


def _reset(base: str, account: "_User") -> Any:
    session = HeadlessSession(base)
    response = session.post("auth/password/request", {"email": account.email})
    assert response.status_code == 200
    key = key_from_link(link_in_last_mail(RESET_PREFIX), RESET_PREFIX)
    return session.post("auth/password/reset", {"key": key, "password": NEW_PASSWORD})


def _codes_exist(account: "_User") -> bool:
    found: bool = Authenticator.objects.filter(
        user_id=account.pk, type=Authenticator.Type.RECOVERY_CODES
    ).exists()
    return found


@pytest.mark.parametrize("origin", ["", ADMIN_ORIGIN], ids=["off", "on"])
@either_power
@pytest.mark.parametrize("base", [BROWSER, APP], ids=["browser", "app"])
def test_a_reset_keeps_the_passkeys_and_the_codes(
    base: str, power: str, origin: str, settings: Any
) -> None:
    settings.ADMIN_WEBAUTHN_ORIGIN = origin
    account = verified_account(mfa=False, **{power: True})
    passkey = new_passkey()
    signed_in = added(base, account, passkey)
    assert _codes_exist(account)
    before = changes(account)

    response = _reset(base, account)

    assert response.status_code == 401
    assert len(passkeys(account)) == 1
    assert _codes_exist(account)
    assert changes(account) == before
    # Every session still ended.
    assert signed_in.get("auth/session").status_code in (401, 410)
    # The kept passkey is still asked for after the new password.
    session = HeadlessSession(base)
    waiting = session.login(account.email, NEW_PASSWORD)
    assert waiting.status_code == 401
    assert send_passkey(session, AUTHENTICATE_PATH, passkey).status_code == 200
    alone = HeadlessSession(base)
    assert send_passkey(alone, LOGIN_PATH, passkey).status_code == 200


@either_power
def test_the_status_is_the_stored_one(power: str) -> None:
    """Never the instance's: a grant or a demotion may have just committed."""
    promoted = verified_account(mfa=False)
    demoted = verified_account(mfa=False, **{power: True})
    for account in (promoted, demoted):
        stored_passkey(account)
    accounts = get_user_model().objects
    accounts.filter(pk=promoted.pk).update(**{power: True})
    accounts.filter(pk=demoted.pk).update(**{power: False})

    with transaction.atomic():
        remove_passkeys_after_reset(promoted)
        remove_passkeys_after_reset(demoted)

    assert len(passkeys(promoted)) == 1
    assert changes(promoted) == []
    assert passkeys(demoted) == []
    assert changes(demoted) == [{"change": "removed", "type": "webauthn"}]
