"""Staff sign in to the admin with a passkey (issue #466, ADR 0158).

With ``ADMIN_WEBAUTHN_ORIGIN`` set, a passkey from the admin's origin opens
the admin for active staff, alone or after a password, and allows a write
after a reauthentication, within the same two time limits as a code. The
set-up page and the staff grant take a passkey too. With the setting empty
the admin takes TOTP only, as before. Staff with TOTP are never affected.
Made-up data only.
"""

from typing import TYPE_CHECKING, Any

import pytest
from allauth.mfa.models import Authenticator
from allauth.mfa.recovery_codes.internal.auth import RecoveryCodes
from django.contrib.auth.models import Group
from django.test import Client
from django.urls import reverse

from apps.accounts.admin import (
    GRANT_NEEDS_MFA_MESSAGE,
    GRANT_NEEDS_MFA_OR_PASSKEY_MESSAGE,
)
from apps.accounts.mfa import has_admin_method
from apps.accounts.tests.admin import (
    age_mfa_steps,
    sign_in_to_admin,
    staff_with_totp,
)
from apps.accounts.tests.factories import UserFactory, enroll_totp, totp_code
from apps.accounts.tests.headless import BROWSER, HeadlessSession
from apps.accounts.tests.passkey_flows import (
    ADMIN_ORIGIN,
    AUTHENTICATE_PATH,
    LOGIN_PATH,
    REAUTHENTICATE_PATH,
    request_options,
    send_passkey,
    stored_passkey,
    use_passkey_settings,
    verified_account,
)
from apps.accounts.tests.webauthn import SoftwarePasskey
from apps.audit.models import AuditAction, AuditEvent
from config.admin import MFA_OR_PASSKEY_REQUIRED_MESSAGE, MFA_REQUIRED_MESSAGE

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

pytestmark = pytest.mark.django_db

GROUP_ADD = {"name": "made-up group"}


@pytest.fixture(autouse=True)
def _passkey_settings(settings: Any) -> None:
    use_passkey_settings(settings)
    settings.ADMIN_WEBAUTHN_ORIGIN = ADMIN_ORIGIN


def _passkey_staff(**fields: Any) -> tuple["_User", SoftwarePasskey]:
    """A superuser whose only method is a passkey."""
    fields = {"is_staff": True, "is_superuser": True, **fields}
    account = verified_account(mfa=False, **fields)
    return account, stored_passkey(account)


def _signed_in(passkey: SoftwarePasskey) -> HeadlessSession:
    """Signed in on the admin's page with the passkey alone."""
    session = HeadlessSession(BROWSER)
    response = send_passkey(session, LOGIN_PATH, passkey, origin=ADMIN_ORIGIN)
    assert response.status_code == 200, response.content
    return session


def _open(session: HeadlessSession) -> int:
    return int(session.client.get(reverse("admin:index")).status_code)


def _add_group(session: HeadlessSession) -> Any:
    return session.client.post(
        reverse("admin:auth_group_add"), GROUP_ADD, headers=session._headers()
    )


# Signing in.


def test_a_passkey_alone_opens_the_admin_and_makes_an_audited_change() -> None:
    staff, passkey = _passkey_staff()

    session = _signed_in(passkey)

    assert _open(session) == 200
    assert _add_group(session).status_code == 302
    group = Group.objects.get(name=GROUP_ADD["name"])
    event = AuditEvent.objects.get(action=AuditAction.ADMIN_ADD)
    assert event.actor_user_id == staff.pk
    assert event.target_object_id == str(group.pk)


def test_a_passkey_after_a_password_opens_the_admin() -> None:
    """The way in for a passkey the browser does not list for a login."""
    staff, passkey = _passkey_staff()
    session = HeadlessSession(BROWSER)
    waiting = session.login(staff.email)
    assert waiting.status_code == 401
    [pending] = [
        flow for flow in waiting.json()["data"]["flows"] if flow.get("is_pending")
    ]
    assert pending == {
        "id": "mfa_authenticate",
        "is_pending": True,
        "types": ["webauthn"],
    }
    assert _open(session) == 302

    response = send_passkey(session, AUTHENTICATE_PATH, passkey, origin=ADMIN_ORIGIN)

    assert response.status_code == 200, response.content
    assert _open(session) == 200
    assert _add_group(session).status_code == 302


def test_the_password_alone_opens_nothing(client: Client) -> None:
    staff, _ = _passkey_staff()
    client.force_login(staff)
    session = client.session
    del session["account_authentication_methods"]
    session.save()

    response = client.get(reverse("admin:index"))

    assert response.status_code == 302


# The time limits.


def test_a_session_past_its_limit_gets_the_login_page(settings: Any) -> None:
    _, passkey = _passkey_staff()
    session = _signed_in(passkey)
    age_mfa_steps(session.store(), settings.ADMIN_SESSION_SECONDS + 5)

    assert _open(session) == 302

    response = send_passkey(session, REAUTHENTICATE_PATH, passkey, origin=ADMIN_ORIGIN)
    assert response.status_code == 200, response.content
    assert _open(session) == 200


def test_a_stale_write_runs_nothing_until_a_passkey_reauthentication(
    settings: Any,
) -> None:
    _, passkey = _passkey_staff()
    session = _signed_in(passkey)
    age_mfa_steps(session.store(), settings.ADMIN_REAUTHENTICATION_SECONDS + 5)
    assert _open(session) == 200

    refused = _add_group(session)

    assert refused.status_code == 302
    assert refused["Location"].startswith(reverse("admin:login"))
    assert not Group.objects.filter(name=GROUP_ADD["name"]).exists()

    response = send_passkey(session, REAUTHENTICATE_PATH, passkey, origin=ADMIN_ORIGIN)
    assert response.status_code == 200, response.content
    assert _add_group(session).status_code == 302
    assert Group.objects.filter(name=GROUP_ADD["name"]).exists()


def test_a_removed_passkey_closes_the_admin_at_the_next_request() -> None:
    staff, passkey = _passkey_staff()
    session = _signed_in(passkey)
    assert _open(session) == 200

    Authenticator.objects.filter(user_id=staff.pk).delete()

    assert _open(session) == 302


# Who has a method.


def test_recovery_codes_alone_are_never_a_method() -> None:
    account = verified_account(mfa=False, is_staff=True)
    RecoveryCodes.activate(account)

    assert not has_admin_method(account)


@pytest.mark.parametrize(
    ("origin", "passkey", "totp", "expected"),
    [
        (ADMIN_ORIGIN, True, False, True),
        (ADMIN_ORIGIN, False, True, True),
        (ADMIN_ORIGIN, False, False, False),
        ("", True, False, False),
        ("", True, True, True),
        ("", False, True, True),
    ],
)
def test_the_method_follows_the_setting(
    settings: Any, origin: str, passkey: bool, totp: bool, expected: bool
) -> None:
    settings.ADMIN_WEBAUTHN_ORIGIN = origin
    account = verified_account(mfa=False, is_staff=True)
    if passkey:
        stored_passkey(account)
    if totp:
        enroll_totp(account)

    assert has_admin_method(account) is expected


# The set-up page.


def test_staff_with_no_method_are_told_of_both(client: Client) -> None:
    account = verified_account(mfa=False, is_staff=True)
    client.force_login(account)

    page = client.get(reverse("admin:login"))

    assert page.status_code == 403
    assert MFA_OR_PASSKEY_REQUIRED_MESSAGE in page.content.decode()
    assert "passkey" in MFA_OR_PASSKEY_REQUIRED_MESSAGE
    assert "authenticator app" in MFA_OR_PASSKEY_REQUIRED_MESSAGE


def test_clearing_the_setting_closes_the_admin_to_passkey_only_staff(
    settings: Any,
) -> None:
    _, passkey = _passkey_staff()
    session = _signed_in(passkey)
    settings.ADMIN_WEBAUTHN_ORIGIN = ""

    page = session.client.get(reverse("admin:login"))

    assert _open(session) == 302
    assert page.status_code == 403
    assert MFA_REQUIRED_MESSAGE in page.content.decode()


# The staff grant.


def _grant(client: Client, account: "_User", field: str) -> Any:
    client.force_login(UserFactory.create(is_staff=True, is_superuser=True))
    return client.post(
        reverse("admin:accounts_user_change", args=[account.pk]),
        {"email": account.email, "is_active": "on", field: "on"},
    )


@pytest.mark.parametrize("field", ["is_staff", "is_superuser"])
def test_a_passkey_allows_a_staff_grant(client: Client, field: str) -> None:
    account = verified_account(mfa=False)
    stored_passkey(account)

    response = _grant(client, account, field)

    assert response.status_code == 302
    account.refresh_from_db()
    assert getattr(account, field) is True


@pytest.mark.parametrize("field", ["is_staff", "is_superuser"])
@pytest.mark.parametrize(
    ("origin", "message"),
    [
        (ADMIN_ORIGIN, GRANT_NEEDS_MFA_OR_PASSKEY_MESSAGE),
        ("", GRANT_NEEDS_MFA_MESSAGE),
    ],
)
def test_a_grant_without_a_method_is_refused(
    client: Client, settings: Any, field: str, origin: str, message: str
) -> None:
    settings.ADMIN_WEBAUTHN_ORIGIN = origin
    account = verified_account(mfa=False)
    RecoveryCodes.activate(account)

    response = _grant(client, account, field)

    assert response.status_code == 200
    errors = response.context["adminform"].form.errors[field]
    assert message in [str(error) for error in errors]
    account.refresh_from_db()
    assert not getattr(account, field)


# Staff with TOTP.


@pytest.mark.parametrize("origin", ["", ADMIN_ORIGIN], ids=["off", "on"])
def test_staff_with_totp_sign_in_and_write_as_before(
    settings: Any, origin: str
) -> None:
    settings.ADMIN_WEBAUTHN_ORIGIN = origin
    staff, secret = staff_with_totp(is_superuser=True)
    session = sign_in_to_admin(staff, secret)
    assert _open(session) == 200
    age_mfa_steps(session.store(), settings.ADMIN_REAUTHENTICATION_SECONDS + 5)
    assert _add_group(session)["Location"].startswith(reverse("admin:login"))

    assert session.mfa_reauthenticate(totp_code(secret, 1)).status_code == 200

    assert _add_group(session).status_code == 302
    assert Group.objects.filter(name=GROUP_ADD["name"]).exists()


def test_a_player_gets_no_admin_session_from_the_admin_page() -> None:
    player = verified_account(mfa=False)
    passkey = stored_passkey(player)
    session = HeadlessSession(BROWSER)
    credential = passkey.sign_in(
        request_options(session, LOGIN_PATH), origin=ADMIN_ORIGIN
    )

    response = session.post(LOGIN_PATH, {"credential": credential})

    assert response.status_code == 400
    assert session.get("auth/session").status_code == 401
