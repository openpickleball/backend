"""The admin's origin is accepted for staff only (issue #466, ADR 0158).

A passkey from ``ADMIN_WEBAUTHN_ORIGIN`` passes passkey login, the step
after a password, and a reauthentication, and only for an Account that is
active staff in the database at that moment. Everyone else gets allauth's
``incorrect_code``, and so does everyone when the setting is empty. It
never adds a passkey. Accepting it for a player would let a flaw in a page
on the API's host ask players for their passkeys, so each step is tested
on both clients. Made-up data only.
"""

from typing import TYPE_CHECKING, Any

import pytest
from django.contrib.auth import get_user_model

from apps.accounts import mfa_views
from apps.accounts.tests.headless import APP, BROWSER
from apps.accounts.tests.passkey_flows import (
    ADMIN_ORIGIN,
    AUTHENTICATE_PATH,
    LOGIN_PATH,
    REAUTHENTICATE_PATH,
    creation_options,
    error_codes,
    new_passkey,
    passkeys,
    post_registration,
    ready_for,
    request_options,
    send_passkey,
    stored_passkey,
    use_passkey_settings,
    verified_account,
)

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

pytestmark = pytest.mark.django_db

every_client = pytest.mark.parametrize("base", [BROWSER, APP], ids=["browser", "app"])
every_step = pytest.mark.parametrize(
    "path",
    [LOGIN_PATH, AUTHENTICATE_PATH, REAUTHENTICATE_PATH],
    ids=["login", "after-password", "reauthenticate"],
)


@pytest.fixture(autouse=True)
def _passkey_settings(settings: Any) -> None:
    use_passkey_settings(settings)
    settings.ADMIN_WEBAUTHN_ORIGIN = ADMIN_ORIGIN


def _account(**fields: Any) -> "_User":
    return verified_account(mfa=False, **fields)


def _store(account: "_User", **fields: Any) -> None:
    """Change the stored row only, as another request would."""
    get_user_model().objects.filter(pk=account.pk).update(**fields)


def _assert_refused(response: Any) -> None:
    assert response.status_code == 400, response.content
    assert error_codes(response) == ["incorrect_code"]


@every_step
@every_client
def test_active_staff_may_use_a_passkey_from_the_admin(base: str, path: str) -> None:
    staff = _account(is_staff=True)
    passkey = stored_passkey(staff)
    session = ready_for(base, staff, passkey, path)

    response = send_passkey(session, path, passkey, origin=ADMIN_ORIGIN)

    assert response.status_code == 200, response.content


@every_step
@every_client
def test_a_player_may_not_and_keeps_the_challenge(base: str, path: str) -> None:
    player = _account()
    passkey = stored_passkey(player)
    session = ready_for(base, player, passkey, path)
    options = request_options(session, path)
    from_admin = passkey.sign_in(options, origin=ADMIN_ORIGIN)

    _assert_refused(session.post(path, {"credential": from_admin}))

    # Refused before allauth verified it, so the PWA's answer still works.
    from_pwa = passkey.sign_in(options)
    assert session.post(path, {"credential": from_pwa}).status_code == 200


@every_step
def test_a_superuser_who_is_not_staff_may_not(path: str) -> None:
    account = _account(is_superuser=True)
    passkey = stored_passkey(account)
    session = ready_for(BROWSER, account, passkey, path)

    _assert_refused(send_passkey(session, path, passkey, origin=ADMIN_ORIGIN))


@pytest.mark.parametrize("path", [LOGIN_PATH, AUTHENTICATE_PATH])
@every_client
def test_inactive_staff_may_not(base: str, path: str) -> None:
    staff = _account(is_staff=True)
    passkey = stored_passkey(staff)
    session = ready_for(base, staff, passkey, path)
    _store(staff, is_active=False)

    _assert_refused(send_passkey(session, path, passkey, origin=ADMIN_ORIGIN))


@every_step
@every_client
def test_staff_demoted_before_the_account_lock_may_not(
    base: str, path: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The status is read again under the Account's lock, never from the
    instance the request loaded or the one the input checked."""
    staff = _account(is_staff=True)
    passkey = stored_passkey(staff)
    session = ready_for(base, staff, passkey, path)
    credential = passkey.sign_in(request_options(session, path), origin=ADMIN_ORIGIN)
    lock = mfa_views._lock_account

    def demoted_meanwhile(pk: int) -> None:
        _store(staff, is_staff=False)
        lock(pk)

    monkeypatch.setattr(mfa_views, "_lock_account", demoted_meanwhile)

    _assert_refused(session.post(path, {"credential": credential}))


@every_step
@every_client
def test_no_one_may_with_the_setting_empty(base: str, path: str, settings: Any) -> None:
    settings.ADMIN_WEBAUTHN_ORIGIN = ""
    staff = _account(is_staff=True, is_superuser=True)
    passkey = stored_passkey(staff)
    session = ready_for(base, staff, passkey, path)

    _assert_refused(send_passkey(session, path, passkey, origin=ADMIN_ORIGIN))


@every_step
@pytest.mark.parametrize(
    "origin",
    [
        "https://openpb.example.org",
        "https://api.example.org:8443",
        "http://api.example.org",
        "https://api.example.org/",
        "https://evil.test",
    ],
)
def test_an_origin_in_neither_setting_is_refused_for_staff(
    path: str, origin: str
) -> None:
    staff = _account(is_staff=True)
    passkey = stored_passkey(staff)
    session = ready_for(BROWSER, staff, passkey, path)

    _assert_refused(send_passkey(session, path, passkey, origin=origin))


@every_step
def test_an_empty_origin_does_not_match_the_empty_setting(
    path: str, settings: Any
) -> None:
    settings.ADMIN_WEBAUTHN_ORIGIN = ""
    staff = _account(is_staff=True)
    passkey = stored_passkey(staff)
    session = ready_for(BROWSER, staff, passkey, path)
    passkey.origin = ""

    _assert_refused(send_passkey(session, path, passkey))


@every_client
def test_staff_may_not_add_a_passkey_from_the_admin(base: str) -> None:
    staff = _account(is_staff=True)
    first = stored_passkey(staff)
    session = ready_for(base, staff, first, REAUTHENTICATE_PATH)
    assert send_passkey(session, REAUTHENTICATE_PATH, first).status_code == 200
    credential = new_passkey().register(creation_options(session), origin=ADMIN_ORIGIN)

    _assert_refused(post_registration(session, credential))

    assert len(passkeys(staff)) == 1
