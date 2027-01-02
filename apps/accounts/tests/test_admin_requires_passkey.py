"""With ``ADMIN_REQUIRE_PASSKEY`` on, the admin takes only a passkey (issue
#979, ADR 0158).

A TOTP or recovery code neither opens the admin nor allows a change, and a
code after a passkey step neither extends nor replaces that step. Staff or
superuser status goes only to an Account with a passkey. With the setting off
the same steps give what they gave before, with ``ADMIN_WEBAUTHN_ORIGIN`` set
or empty. Made-up data only.
"""

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import pytest
from allauth.account.authentication import AUTHENTICATION_METHODS_SESSION_KEY
from django.contrib.auth.models import Group
from django.urls import reverse

from apps.accounts.admin import (
    GRANT_NEEDS_MFA_MESSAGE,
    GRANT_NEEDS_MFA_OR_PASSKEY_MESSAGE,
    GRANT_NEEDS_PASSKEY_MESSAGE,
)
from apps.accounts.mfa import has_admin_method
from apps.accounts.tests.admin import age_mfa_steps, verified_account
from apps.accounts.tests.factories import enroll_totp, totp_code
from apps.accounts.tests.headless import APP, BROWSER, HeadlessSession
from apps.accounts.tests.passkey_flows import (
    ADMIN_ORIGIN,
    LOGIN_PATH,
    REAUTHENTICATE_PATH,
    added,
    new_passkey,
    send_passkey,
    stored_passkey,
    use_passkey_settings,
)
from apps.accounts.tests.webauthn import SoftwarePasskey
from config.admin import PASSKEY_REQUIRED_MESSAGE

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

pytestmark = pytest.mark.django_db

GROUP = "made-up group"
# ADMIN_REQUIRE_PASSKEY and ADMIN_WEBAUTHN_ORIGIN: the requirement, and the two
# ways it is off.
ON = pytest.param(True, ADMIN_ORIGIN, id="on")
OFF = pytest.param(False, ADMIN_ORIGIN, id="off")
OFF_NO_ORIGIN = pytest.param(False, "", id="off-no-origin")
modes = pytest.mark.parametrize(("required", "origin"), [ON, OFF, OFF_NO_ORIGIN])
on_and_off = pytest.mark.parametrize(("required", "origin"), [ON, OFF])


@pytest.fixture
def required() -> bool:
    return True


@pytest.fixture
def origin() -> str:
    return ADMIN_ORIGIN


@pytest.fixture(autouse=True)
def _settings(settings: Any, required: bool, origin: str) -> None:
    use_passkey_settings(settings)
    settings.ADMIN_WEBAUTHN_ORIGIN = origin
    settings.ADMIN_REQUIRE_PASSKEY = required


@dataclass
class Staff:
    """A superuser with a passkey, TOTP, and recovery codes."""

    account: "_User"
    passkey: SoftwarePasskey
    secret: str
    recovery_codes: list[str]

    def code(self, kind: str, step: int = 0) -> str:
        if kind == "totp":
            return totp_code(self.secret, step)
        return self.recovery_codes[step]


@pytest.fixture
def staff() -> Staff:
    account = verified_account(is_staff=True, is_superuser=True)
    enrolled = enroll_totp(account)
    return Staff(
        account, stored_passkey(account), enrolled.secret, enrolled.recovery_codes
    )


def _with_passkey(passkey: SoftwarePasskey) -> HeadlessSession:
    session = HeadlessSession(BROWSER)
    response = send_passkey(session, LOGIN_PATH, passkey, origin=ADMIN_ORIGIN)
    assert response.status_code == 200, response.content
    return session


def _with_code(staff: Staff, kind: str) -> HeadlessSession:
    session = HeadlessSession(BROWSER)
    response = session.mfa_login(staff.account.email, staff.code(kind))
    assert response.status_code == 200, response.content
    return session


def _opens(session: HeadlessSession) -> bool:
    response = session.client.get(reverse("admin:index"))
    assert response.status_code in (200, 302)
    return bool(response.status_code == 200)


def _writes(session: HeadlessSession) -> bool:
    """Whether a change made in the admin goes through."""
    response = session.client.post(
        reverse("admin:auth_group_add"), {"name": GROUP}, headers=session._headers()
    )
    assert response.status_code == 302
    made = Group.objects.filter(name=GROUP).exists()
    assert made is not response["Location"].startswith(reverse("admin:login"))
    return made


# AC1: what opens the admin.


@modes
@pytest.mark.parametrize("kind", ["totp", "recovery"])
def test_a_code_opens_the_admin_only_without_the_requirement(
    staff: Staff, kind: str, required: bool
) -> None:
    session = _with_code(staff, kind)

    assert _opens(session) is not required
    assert _writes(session) is not required


@on_and_off
def test_a_passkey_opens_the_admin_and_makes_a_change(staff: Staff) -> None:
    session = _with_passkey(staff.passkey)

    assert _opens(session)
    assert _writes(session)


@on_and_off
@pytest.mark.parametrize("kind", ["totp", "recovery"])
def test_a_passkey_after_a_code_opens_the_admin(staff: Staff, kind: str) -> None:
    session = _with_code(staff, kind)

    response = send_passkey(
        session, REAUTHENTICATE_PATH, staff.passkey, origin=ADMIN_ORIGIN
    )

    assert response.status_code == 200, response.content
    assert _opens(session)
    assert _writes(session)


# AC2: a code beside a passkey step.


@on_and_off
@pytest.mark.parametrize("kind", ["totp", "recovery"])
def test_a_code_does_not_extend_an_admin_session(
    staff: Staff, kind: str, required: bool, settings: Any
) -> None:
    session = _with_passkey(staff.passkey)
    age_mfa_steps(session.store(), settings.ADMIN_SESSION_SECONDS + 5)
    assert not _opens(session)

    assert session.mfa_reauthenticate(staff.code(kind)).status_code == 200

    assert _opens(session) is not required


@on_and_off
@pytest.mark.parametrize("kind", ["totp", "recovery"])
def test_a_code_does_not_confirm_a_change(
    staff: Staff, kind: str, required: bool, settings: Any
) -> None:
    session = _with_passkey(staff.passkey)
    age_mfa_steps(session.store(), settings.ADMIN_REAUTHENTICATION_SECONDS + 5)
    assert _opens(session)
    assert not _writes(session)

    assert session.mfa_reauthenticate(staff.code(kind)).status_code == 200

    assert _opens(session)
    assert _writes(session) is not required


@on_and_off
@pytest.mark.parametrize("kind", ["totp", "recovery"])
def test_a_later_code_takes_nothing_away(staff: Staff, kind: str) -> None:
    session = _with_passkey(staff.passkey)

    assert session.mfa_reauthenticate(staff.code(kind)).status_code == 200

    assert _opens(session)
    assert _writes(session)


def test_a_passkey_confirms_a_change_again(staff: Staff, settings: Any) -> None:
    session = _with_passkey(staff.passkey)
    age_mfa_steps(session.store(), settings.ADMIN_SESSION_SECONDS + 5)

    response = send_passkey(
        session, REAUTHENTICATE_PATH, staff.passkey, origin=ADMIN_ORIGIN
    )

    assert response.status_code == 200, response.content
    assert _opens(session)
    assert _writes(session)


def test_a_step_with_no_type_is_no_passkey_step(staff: Staff) -> None:
    """Fail closed on a record that does not say what it was."""
    session = _with_passkey(staff.passkey)
    store = session.store()
    store[AUTHENTICATION_METHODS_SESSION_KEY] = [
        {key: value for key, value in record.items() if key != "type"}
        for record in store[AUTHENTICATION_METHODS_SESSION_KEY]
    ]
    store.save()

    assert not _opens(session)


# Who has a method, and the set-up page.


@modes
def test_an_authenticator_app_is_a_method_only_without_the_requirement(
    required: bool,
) -> None:
    account = verified_account(is_staff=True)
    enroll_totp(account)

    assert has_admin_method(account) is not required


def test_staff_without_a_passkey_are_told_to_add_one() -> None:
    account = verified_account(is_staff=True)
    enrolled = enroll_totp(account)
    session = HeadlessSession(BROWSER)
    session.mfa_login(account.email, totp_code(enrolled.secret))

    page = session.client.get(reverse("admin:login"))

    assert page.status_code == 403
    content = page.content.decode()
    assert PASSKEY_REQUIRED_MESSAGE in content
    assert "passkey" in PASSKEY_REQUIRED_MESSAGE
    assert "OPEN app" in PASSKEY_REQUIRED_MESSAGE
    assert "two" in PASSKEY_REQUIRED_MESSAGE.lower()
    assert "authenticator app" not in content
    assert "code" not in PASSKEY_REQUIRED_MESSAGE
    assert account.email not in content


def test_a_first_passkey_added_in_the_app_then_opens_the_admin() -> None:
    account = verified_account(is_staff=True, is_superuser=True)
    passkey = new_passkey()
    added(APP, account, passkey)

    session = _with_passkey(passkey)

    assert _opens(session)
    assert _writes(session)


# AC5: the grant.


def _grant(staff: Staff, account: "_User", **fields: str) -> Any:
    session = _with_passkey(staff.passkey)
    return session.client.post(
        reverse("admin:accounts_user_change", args=[account.pk]),
        {"email": account.email, "is_active": "on", **fields},
        headers=session._headers(),
    )


@on_and_off
@pytest.mark.parametrize("field", ["is_staff", "is_superuser"])
def test_a_grant_needs_a_passkey_only_with_the_requirement(
    staff: Staff, field: str, required: bool
) -> None:
    account = verified_account()
    enroll_totp(account)

    response = _grant(staff, account, **{field: "on"})

    account.refresh_from_db()
    assert getattr(account, field) is not required
    if required:
        assert response.status_code == 200
        errors = response.context["adminform"].form.errors[field]
        assert [str(error) for error in errors] == [GRANT_NEEDS_PASSKEY_MESSAGE]


@pytest.mark.parametrize("field", ["is_staff", "is_superuser"])
def test_a_grant_goes_to_an_account_with_a_passkey(staff: Staff, field: str) -> None:
    account = verified_account()
    stored_passkey(account)

    assert _grant(staff, account, **{field: "on"}).status_code == 302

    account.refresh_from_db()
    assert getattr(account, field) is True


def test_an_existing_grant_is_not_checked_again(staff: Staff) -> None:
    account = verified_account(is_staff=True)
    enroll_totp(account)

    response = _grant(staff, account, is_staff="on", is_active="")

    assert response.status_code == 302
    account.refresh_from_db()
    assert account.is_staff
    assert not account.is_active


def test_the_grant_message_asks_for_a_passkey_and_a_spare() -> None:
    assert "passkey" in GRANT_NEEDS_PASSKEY_MESSAGE
    assert "different devices" in GRANT_NEEDS_PASSKEY_MESSAGE
    assert "authenticator app" not in GRANT_NEEDS_PASSKEY_MESSAGE
    assert (
        len(
            {
                GRANT_NEEDS_PASSKEY_MESSAGE,
                GRANT_NEEDS_MFA_MESSAGE,
                GRANT_NEEDS_MFA_OR_PASSKEY_MESSAGE,
            }
        )
        == 3
    )
