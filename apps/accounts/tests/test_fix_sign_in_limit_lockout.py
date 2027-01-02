"""Someone else in an Account cannot use up the player's removals (#976).

Every change to the sign-in methods counted against one limit for the whole
Account. Someone with a session that passed the second factor could add a
method of their own, make new recovery codes until the limit, and the player
who read the email about it could not remove that method for an hour. What
adds is still limited for the Account, so its emails stay bounded, and a
removal counts only in the session that makes it. Made-up data only.
"""

from typing import TYPE_CHECKING, Any

import pytest
from allauth.mfa.models import Authenticator

from apps.accounts.passkeys import public_passkey_id
from apps.accounts.tests.factories import enroll_totp, totp_code
from apps.accounts.tests.headless import APP, BROWSER, HeadlessSession
from apps.accounts.tests.passkey_flows import (
    LOGIN_PATH,
    PASSKEY_PATH,
    REAUTHENTICATE_PATH,
    add,
    new_passkey,
    passkeys,
    send_passkey,
    stored_passkey,
    use_passkey_settings,
    verified_account,
)
from apps.accounts.tests.sign_in_changes import CODES_PATH, TOTP_PATH

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

pytestmark = pytest.mark.django_db

PER_HOUR = 20
both_clients = pytest.mark.parametrize("base", [APP, BROWSER], ids=["app", "browser"])


@pytest.fixture(autouse=True)
def _passkey_settings(settings: Any) -> None:
    use_passkey_settings(settings)


def _two_sessions_by_totp(
    base: str, account: "_User"
) -> tuple[HeadlessSession, HeadlessSession]:
    """Two sessions of ``account``, each past a two-factor reauthentication."""
    enrollment = enroll_totp(account)
    sessions = []
    for turn in (0, 1):
        session = HeadlessSession(base)
        login = session.mfa_login(account.email, enrollment.recovery_codes[turn])
        assert login.status_code == 200
        code = totp_code(enrollment.secret, turn)
        assert session.mfa_reauthenticate(code).status_code == 200
        sessions.append(session)
    return sessions[0], sessions[1]


def _two_sessions_by_passkey(
    base: str, account: "_User"
) -> tuple[HeadlessSession, HeadlessSession]:
    passkey = stored_passkey(account)
    sessions = []
    for _ in range(2):
        session = HeadlessSession(base)
        assert send_passkey(session, LOGIN_PATH, passkey).status_code == 200
        answer = send_passkey(session, REAUTHENTICATE_PATH, passkey)
        assert answer.status_code == 200
        sessions.append(session)
    return sessions[0], sessions[1]


def _use_up_additions(intruder: HeadlessSession, player: HeadlessSession) -> None:
    """New codes until the limit, which then holds in both sessions. The
    player's own refused tries must not cost them their removals."""
    for _ in range(PER_HOUR - 1):
        assert intruder.post(CODES_PATH, {}).status_code == 200
    assert intruder.post(CODES_PATH, {}).status_code == 429
    for _ in range(PER_HOUR + 1):
        assert player.post(CODES_PATH, {}).status_code == 429


@both_clients
def test_a_planted_passkey_can_be_removed(base: str) -> None:
    account = verified_account()
    intruder, player = _two_sessions_by_totp(base, account)
    assert add(intruder, new_passkey()).status_code == 200
    [planted] = passkeys(account)
    _use_up_additions(intruder, player)
    for session in (intruder, player):
        assert add(session, new_passkey()).status_code == 429

    removed = player.delete_json(
        PASSKEY_PATH, {"authenticators": [public_passkey_id(planted)]}
    )

    assert removed.status_code == 200, removed.content
    assert passkeys(account) == []


@both_clients
def test_a_planted_authenticator_app_can_be_removed(base: str) -> None:
    account = verified_account()
    intruder, player = _two_sessions_by_passkey(base, account)
    secret: str = intruder.get(TOTP_PATH).json()["meta"]["secret"]
    added = intruder.post(TOTP_PATH, {"code": totp_code(secret)})
    assert added.status_code == 200
    _use_up_additions(intruder, player)

    removed = player.delete(TOTP_PATH)

    assert removed.status_code == 200, removed.content
    kinds = Authenticator.objects.filter(user=account).values_list("type", flat=True)
    assert sorted(kinds) == ["recovery_codes", "webauthn"]
