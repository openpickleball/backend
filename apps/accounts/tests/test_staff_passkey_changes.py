"""With ``ADMIN_REQUIRE_PASSKEY`` on, staff passkeys change only after a
passkey step (issue #979, ADR 0158).

Otherwise a phished password and code could add a passkey and open the admin
with it. The rule is for an Account with ``is_staff`` or ``is_superuser`` that
has a passkey, on both clients: its latest reauthentication must be a passkey
one. The first passkey is added as before, and nothing changes for anyone else
or with the setting off. Made-up data only.
"""

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import pytest
from allauth.account import app_settings as account_settings
from allauth.mfa.models import Authenticator

from apps.accounts.mfa import has_passkey
from apps.accounts.passkeys import public_passkey_id, remove_lost_method
from apps.accounts.tests.admin import age_mfa_steps, verified_account
from apps.accounts.tests.factories import enroll_totp, totp_code
from apps.accounts.tests.headless import APP, BROWSER, HeadlessSession
from apps.accounts.tests.passkey_flows import (
    ADMIN_ORIGIN,
    LOGIN_PATH,
    PASSKEY_PATH,
    add,
    added,
    changes,
    creation_options,
    new_passkey,
    passkeys,
    post_registration,
    reauthenticate_with,
    send_passkey,
    stored_passkey,
    use_passkey_settings,
)
from apps.accounts.tests.webauthn import SoftwarePasskey
from apps.clubs.models import MemberRole
from apps.clubs.tests.factories import OrganizerMemberFactory

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

pytestmark = pytest.mark.django_db

OPTIONS_PATH = f"{PASSKEY_PATH}?passwordless"
CLIENTS = pytest.mark.parametrize("base", [APP, BROWSER])
CODES = pytest.mark.parametrize("kind", ["totp", "recovery"])
POWERS = pytest.mark.parametrize("power", ["is_staff", "is_superuser"])


@pytest.fixture(autouse=True)
def _settings(settings: Any) -> None:
    use_passkey_settings(settings)
    settings.ADMIN_WEBAUTHN_ORIGIN = ADMIN_ORIGIN
    settings.ADMIN_REQUIRE_PASSKEY = True


@dataclass
class Member:
    """An Account with a passkey, TOTP, and recovery codes."""

    account: "_User"
    passkey: SoftwarePasskey
    secret: str
    recovery_codes: list[str]

    def code(self, kind: str, step: int) -> str:
        if kind == "totp":
            return totp_code(self.secret, step)
        return self.recovery_codes[step]

    def signed_in_with(self, base: str, kind: str) -> HeadlessSession:
        """Signed in and just reauthenticated, by password and code alone."""
        session = HeadlessSession(base)
        response = session.mfa_login(self.account.email, self.code(kind, 0))
        assert response.status_code == 200, response.content
        assert session.reauthenticate().status_code == 200
        response = session.mfa_reauthenticate(self.code(kind, 1))
        assert response.status_code == 200, response.content
        return session

    def removal(self) -> dict[str, list[str]]:
        [row] = passkeys(self.account)
        return {"authenticators": [public_passkey_id(row)]}


def _member(**fields: Any) -> Member:
    account = verified_account(**fields)
    enrolled = enroll_totp(account)
    return Member(
        account, stored_passkey(account), enrolled.secret, enrolled.recovery_codes
    )


def _assert_passkey_401(response: Any) -> None:
    assert response.status_code == 401, response.content
    body = response.json()
    assert body["meta"]["is_authenticated"] is True
    assert body["data"]["flows"] == [
        {"id": "mfa_reauthenticate", "types": ["webauthn"]}
    ]


def _ids(account: "_User") -> list[int]:
    return [row.pk for row in passkeys(account)]


# AC3: staff who have a passkey.


@CLIENTS
@CODES
@POWERS
def test_a_code_lets_staff_change_no_passkey(base: str, kind: str, power: str) -> None:
    staff = _member(**{power: True})
    before = _ids(staff.account)
    session = staff.signed_in_with(base, kind)

    _assert_passkey_401(session.get(OPTIONS_PATH))
    _assert_passkey_401(session.get(PASSKEY_PATH))
    _assert_passkey_401(post_registration(session, {}))
    _assert_passkey_401(session.delete_json(PASSKEY_PATH, staff.removal()))

    assert _ids(staff.account) == before
    assert all(change["type"] != "webauthn" for change in changes(staff.account))


@CLIENTS
def test_a_password_session_gets_the_same_answer(base: str) -> None:
    """One refusal, so the app asks once, for the passkey."""
    account = verified_account(is_staff=True)
    session = HeadlessSession(base)
    assert session.login(account.email).status_code == 200
    stored_passkey(account)
    enroll_totp(account)

    _assert_passkey_401(session.get(OPTIONS_PATH))


@CLIENTS
def test_a_passkey_lets_staff_add_and_remove_one(base: str) -> None:
    staff = _member(is_staff=True)
    first = staff.removal()
    session = staff.signed_in_with(base, "totp")
    reauthenticate_with(session, staff.passkey)

    response = add(session, new_passkey())
    assert response.status_code == 200, response.content
    assert len(passkeys(staff.account)) == 2

    response = session.delete_json(PASSKEY_PATH, first)
    assert response.status_code == 200, response.content
    assert len(passkeys(staff.account)) == 1


@CLIENTS
def test_a_code_after_the_passkey_ends_the_permission(base: str) -> None:
    """The latest reauthentication decides, for a finished ceremony too."""
    staff = _member(is_staff=True)
    before = _ids(staff.account)
    session = staff.signed_in_with(base, "totp")
    reauthenticate_with(session, staff.passkey)
    credential = new_passkey().register(creation_options(session))
    code = staff.code("recovery", 0)
    assert session.mfa_reauthenticate(code).status_code == 200

    _assert_passkey_401(post_registration(session, credential))
    _assert_passkey_401(session.delete_json(PASSKEY_PATH, staff.removal()))

    assert _ids(staff.account) == before


@CLIENTS
def test_a_passkey_login_is_no_reauthentication(base: str) -> None:
    staff = _member(is_staff=True)
    session = HeadlessSession(base)
    assert send_passkey(session, LOGIN_PATH, staff.passkey).status_code == 200

    _assert_passkey_401(session.get(OPTIONS_PATH))


@CLIENTS
def test_an_old_passkey_step_does_not_count(base: str) -> None:
    staff = _member(is_staff=True)
    session = staff.signed_in_with(base, "totp")
    reauthenticate_with(session, staff.passkey)
    age_mfa_steps(session.store(), account_settings.REAUTHENTICATION_TIMEOUT + 5)

    _assert_passkey_401(session.get(OPTIONS_PATH))


@CLIENTS
def test_staff_still_rename_a_passkey_after_a_code(base: str) -> None:
    staff = _member(is_staff=True)
    session = staff.signed_in_with(base, "totp")
    [passkey_id] = staff.removal()["authenticators"]

    response = session.put_json(PASSKEY_PATH, {"id": passkey_id, "name": "Laptop"})

    assert response.status_code == 200, response.content


# AC4: the first passkey.


@CLIENTS
@POWERS
def test_staff_add_a_first_passkey_after_a_code(base: str, power: str) -> None:
    account = verified_account(**{power: True})
    secret = enroll_totp(account).secret
    session = HeadlessSession(base)
    session.mfa_login(account.email, totp_code(secret))
    assert session.mfa_reauthenticate(totp_code(secret, 1)).status_code == 200

    response = add(session, new_passkey())

    assert response.status_code == 200, response.content
    assert has_passkey(account)
    # The second one needs the first.
    _assert_passkey_401(session.get(OPTIONS_PATH))


@CLIENTS
def test_staff_with_no_method_add_a_first_passkey(base: str) -> None:
    account = verified_account(is_staff=True)

    added(base, account, new_passkey())

    assert has_passkey(account)


@CLIENTS
def test_staff_add_a_passkey_again_after_a_lost_one_is_removed(base: str) -> None:
    staff = _member(is_staff=True)
    remove_lost_method(staff.account.pk, "webauthn", "Made-up lost phone")
    session = staff.signed_in_with(base, "totp")

    response = add(session, new_passkey())

    assert response.status_code == 200, response.content
    assert has_passkey(staff.account)


# AC7 and AC8: nobody else, and nothing with the setting off.


def _add_and_remove(session: HeadlessSession, member: Member) -> None:
    first = member.removal()
    response = add(session, new_passkey())
    assert response.status_code == 200, response.content
    response = session.delete_json(PASSKEY_PATH, first)
    assert response.status_code == 200, response.content
    assert len(passkeys(member.account)) == 1


@CLIENTS
@CODES
@pytest.mark.parametrize("organizer", [False, True], ids=["player", "organizer"])
def test_players_still_change_passkeys_after_a_code(
    base: str, kind: str, organizer: bool
) -> None:
    player = _member()
    if organizer:
        OrganizerMemberFactory.create(account=player.account, role=MemberRole.ADMIN)
    session = player.signed_in_with(base, kind)

    _add_and_remove(session, player)


@CLIENTS
@CODES
@pytest.mark.parametrize("origin", ["", ADMIN_ORIGIN], ids=["no-origin", "origin"])
def test_staff_change_passkeys_after_a_code_with_the_setting_off(
    settings: Any, base: str, kind: str, origin: str
) -> None:
    settings.ADMIN_WEBAUTHN_ORIGIN = origin
    settings.ADMIN_REQUIRE_PASSKEY = False
    staff = _member(is_staff=True)
    session = staff.signed_in_with(base, kind)

    _add_and_remove(session, staff)


def test_staff_still_change_codes_after_a_code() -> None:
    """Left open: a code no longer opens the admin (ADR 0158)."""
    staff = _member(is_staff=True)
    session = staff.signed_in_with(BROWSER, "totp")

    response = session.post("account/authenticators/recovery-codes", {})

    assert response.status_code == 200, response.content
    assert Authenticator.objects.filter(user_id=staff.account.pk).count() == 3
