"""Staff passkey steps need user verification (issue #466, ADR 0158).

User verification is the device's PIN, fingerprint, or face check. A
passkey step opens the admin and allows a write there, so for an Account
with ``is_staff`` or ``is_superuser`` a touch alone never counts: passkey
login, the step after a password, a reauthentication, and adding a passkey
ask for it as required and refuse an answer without it, from any origin and
whatever ``ADMIN_WEBAUTHN_ORIGIN`` holds. A player's steps are allauth's:
preferred after a password, to reauthenticate, and to add a second factor.
Made-up data only.
"""

from typing import TYPE_CHECKING, Any

import pytest
from allauth.mfa.webauthn.internal.auth import STATE_SESSION_KEY
from django.contrib.auth import get_user_model

from apps.accounts.tests.headless import APP, BROWSER, HeadlessSession
from apps.accounts.tests.passkey_flows import (
    ADMIN_ORIGIN,
    AUTHENTICATE_PATH,
    LOGIN_PATH,
    PASSKEY_PATH,
    PWA,
    REAUTHENTICATE_PATH,
    creation_options,
    error_codes,
    new_passkey,
    passkeys,
    post_registration,
    ready_for,
    request_options,
    send_passkey,
    signed_in,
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
# The steps where a player may answer with a touch.
second_factor_steps = pytest.mark.parametrize(
    "path",
    [AUTHENTICATE_PATH, REAUTHENTICATE_PATH],
    ids=["after-password", "reauthenticate"],
)
either_power = pytest.mark.parametrize("power", ["is_staff", "is_superuser"])
passwordless_or_not = pytest.mark.parametrize(
    "passwordless", [True, False], ids=["passwordless", "second-factor"]
)


@pytest.fixture(autouse=True)
def _passkey_settings(settings: Any) -> None:
    use_passkey_settings(settings)
    settings.ADMIN_WEBAUTHN_ORIGIN = ""


def _account(**fields: Any) -> "_User":
    return verified_account(mfa=False, **fields)


def _promote(account: "_User") -> None:
    """Make the stored Account staff, as a superuser does meanwhile."""
    get_user_model().objects.filter(pk=account.pk).update(is_staff=True)


def _state(session: HeadlessSession) -> Any:
    """The level allauth checks the answer against."""
    return session.store()[STATE_SESSION_KEY]["user_verification"]


def _assert_refused(response: Any) -> None:
    assert response.status_code == 400, response.content
    assert error_codes(response) == ["incorrect_code"]


@either_power
@every_step
@every_client
def test_the_server_asks_for_it_as_required(base: str, path: str, power: str) -> None:
    account = _account(**{power: True})
    passkey = stored_passkey(account)
    session = ready_for(base, account, passkey, path)

    options = request_options(session, path)["publicKey"]

    assert options["userVerification"] == "required"
    assert _state(session) == "required"


@either_power
@every_step
@every_client
def test_a_touch_alone_is_refused(base: str, path: str, power: str) -> None:
    account = _account(**{power: True})
    passkey = stored_passkey(account)
    session = ready_for(base, account, passkey, path)

    _assert_refused(send_passkey(session, path, passkey, user_verified=False))

    assert send_passkey(session, path, passkey).status_code == 200


@every_step
@pytest.mark.parametrize("origin", [PWA, ADMIN_ORIGIN])
def test_a_touch_alone_is_refused_from_either_origin(
    path: str, origin: str, settings: Any
) -> None:
    settings.ADMIN_WEBAUTHN_ORIGIN = ADMIN_ORIGIN
    staff = _account(is_staff=True)
    passkey = stored_passkey(staff)
    session = ready_for(BROWSER, staff, passkey, path)

    _assert_refused(
        send_passkey(session, path, passkey, origin=origin, user_verified=False)
    )


@second_factor_steps
@every_client
def test_an_account_made_staff_after_the_options_still_needs_it(
    base: str, path: str
) -> None:
    """The options asked a player, so allauth would take a touch."""
    account = _account()
    passkey = stored_passkey(account)
    session = ready_for(base, account, passkey, path)
    options = request_options(session, path)
    _promote(account)

    touch = passkey.sign_in(options, user_verified=False)
    _assert_refused(session.post(path, {"credential": touch}))

    # Refused before allauth verified it, so the challenge still works.
    verified = passkey.sign_in(options)
    assert session.post(path, {"credential": verified}).status_code == 200


@second_factor_steps
@every_client
def test_a_players_step_still_takes_a_touch(base: str, path: str) -> None:
    player = _account()
    passkey = stored_passkey(player)
    session = ready_for(base, player, passkey, path)

    options = request_options(session, path)["publicKey"]
    assert options["userVerification"] == "preferred"
    assert _state(session) == "preferred"

    response = send_passkey(session, path, passkey, user_verified=False)
    assert response.status_code == 200, response.content


@pytest.mark.parametrize("path", [AUTHENTICATE_PATH, REAUTHENTICATE_PATH])
def test_staff_get_allauths_options_but_for_that(path: str) -> None:
    """The staff options are built by OPEN: everything else must be what
    allauth gives a player."""
    found: list[dict[str, Any]] = []
    for fields in ({}, {"is_staff": True}):
        account = _account(**fields)
        passkey = stored_passkey(account)
        session = ready_for(BROWSER, account, passkey, path)
        options = request_options(session, path)["publicKey"]
        assert [row["id"] for row in options.pop("allowCredentials")] == [passkey.id]
        assert options.pop("challenge")
        options.pop("userVerification")
        found.append(options)

    assert found[0] == found[1]


@either_power
@passwordless_or_not
@every_client
def test_adding_asks_staff_for_it_as_required(
    base: str, passwordless: bool, power: str
) -> None:
    session = signed_in(base, _account(**{power: True}))

    options = creation_options(session, passwordless=passwordless)["publicKey"]

    selection = options["authenticatorSelection"]
    assert selection["userVerification"] == "required"
    assert _state(session) == "required"
    # allauth's rule for the resident key does not change.
    expected = "required" if passwordless else "discouraged"
    assert selection["residentKey"] == expected


@passwordless_or_not
def test_staff_get_allauths_creation_options_but_for_that(passwordless: bool) -> None:
    found: list[dict[str, Any]] = []
    for fields in ({}, {"is_staff": True}):
        account = _account(**fields)
        session = signed_in(BROWSER, account)
        options = creation_options(session, passwordless=passwordless)["publicKey"]
        assert options.pop("challenge")
        assert options["user"].pop("id")
        assert account.email in options["user"].pop("name")
        options["user"].pop("displayName")
        options["authenticatorSelection"].pop("userVerification")
        found.append(options)

    assert found[0] == found[1]


@either_power
@passwordless_or_not
@every_client
def test_staff_cannot_add_a_passkey_with_a_touch(
    base: str, passwordless: bool, power: str
) -> None:
    account = _account(**{power: True})
    session = signed_in(base, account)
    options = creation_options(session, passwordless=passwordless)

    touch = new_passkey().register(options, user_verified=False)
    _assert_refused(post_registration(session, touch, passwordless=passwordless))
    assert passkeys(account) == []

    verified = new_passkey().register(options)
    response = post_registration(session, verified, passwordless=passwordless)
    assert response.status_code == 200, response.content


def test_an_account_made_staff_after_the_creation_options_still_needs_it() -> None:
    account = _account()
    session = signed_in(BROWSER, account)
    options = creation_options(session, passwordless=False)
    _promote(account)

    touch = new_passkey().register(options, user_verified=False)

    _assert_refused(post_registration(session, touch, passwordless=False))
    assert passkeys(account) == []


@every_client
def test_a_player_still_adds_a_second_factor_with_a_touch(base: str) -> None:
    player = _account()
    session = signed_in(base, player)
    options = creation_options(session, passwordless=False)
    selection = options["publicKey"]["authenticatorSelection"]
    assert selection["userVerification"] == "preferred"

    touch = new_passkey().register(options, user_verified=False, resident=False)
    response = post_registration(session, touch, passwordless=False)

    assert response.status_code == 200, response.content


@passwordless_or_not
def test_staff_creation_options_still_need_a_reauthentication(
    passwordless: bool,
) -> None:
    staff = _account(is_staff=True)
    session = HeadlessSession(BROWSER)
    assert session.login(staff.email).status_code == 200

    query = "?passwordless" if passwordless else ""
    response = session.get(f"{PASSKEY_PATH}{query}")

    assert response.status_code == 401
    assert "creation_options" not in response.content.decode()
