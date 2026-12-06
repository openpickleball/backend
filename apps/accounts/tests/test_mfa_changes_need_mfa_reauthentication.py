"""Two-factor changes on an Account with two-factor on need a two-factor
reauthentication (#464, ADR 0105).

For an Account that already has MFA (TOTP or a passkey), adding a passkey
(its creation options included), adding TOTP, making new recovery codes,
and removing TOTP or a passkey need the session's latest reauthentication,
within ACCOUNT_REAUTHENTICATION_TIMEOUT, to be a two-factor one (a code,
a recovery code, or a passkey). A password reauthentication gets allauth's
401 listing only the MFA flow, and nothing changes. Otherwise the password
plus a session that passed MFA could mint a new factor, or turn two-factor
off, and then change the login email. An Account setting up its first
factor keeps the earlier rules. Made-up data only.
"""

from datetime import timedelta
from typing import TYPE_CHECKING, Any

import pytest
from allauth.account import app_settings as account_settings
from allauth.account.internal.flows.login import AUTHENTICATION_METHODS_SESSION_KEY
from allauth.account.models import EmailAddress
from allauth.mfa.models import Authenticator
from django.utils import timezone

from apps.accounts.mfa import has_mfa
from apps.accounts.passkeys import public_passkey_id
from apps.accounts.tests.factories import UserFactory, enroll_totp, totp_code
from apps.accounts.tests.headless import APP, BROWSER, PASSWORD, HeadlessSession
from apps.accounts.tests.passkey_flows import (
    PASSKEY_PATH,
    add,
    added,
    creation_options,
    new_passkey,
    reauthenticate_with,
    use_passkey_settings,
)

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

pytestmark = pytest.mark.django_db

TOTP_PATH = "account/authenticators/totp"
CODES_PATH = "account/authenticators/recovery-codes"
NEW = "two.factor.change@example.org"
CLIENTS = pytest.mark.parametrize("base", [APP, BROWSER])


@pytest.fixture(autouse=True)
def _passkey_settings(settings: Any) -> None:
    use_passkey_settings(settings)


@pytest.fixture
def account() -> "_User":
    account: _User = UserFactory.create(password=PASSWORD)
    EmailAddress.objects.create(
        user=account, email=account.email, verified=True, primary=True
    )
    return account


def _flow_ids(response: Any) -> list[str]:
    return [flow["id"] for flow in response.json()["data"]["flows"]]


def _assert_mfa_401(response: Any) -> None:
    assert response.status_code == 401, response.content
    assert response.json()["meta"]["is_authenticated"] is True
    assert _flow_ids(response) == ["mfa_reauthenticate"]


def _signed_in_with_totp(base: str, account: "_User") -> tuple[HeadlessSession, str]:
    """A session that passed MFA with a code, then reauthenticated with the
    password only."""
    secret = enroll_totp(account).secret
    session = HeadlessSession(base)
    response = session.mfa_login(account.email, totp_code(secret))
    assert response.status_code == 200, response.content
    assert session.reauthenticate().status_code == 200
    return session, secret


def _code_reauthenticate(session: HeadlessSession, secret: str) -> None:
    response = session.post("auth/2fa/reauthenticate", {"code": totp_code(secret, 1)})
    assert response.status_code == 200, response.content


def _authenticators(account: "_User") -> list[tuple[str, int]]:
    return sorted(
        Authenticator.objects.filter(user_id=account.pk).values_list("type", "pk")
    )


def _codes_seed(account: "_User") -> Any:
    return Authenticator.objects.get(
        user_id=account.pk, type=Authenticator.Type.RECOVERY_CODES
    ).data


# Each change, after a password reauthentication: refused, nothing changes.


@CLIENTS
def test_new_recovery_codes_need_a_two_factor_step(base: str, account: "_User") -> None:
    session, secret = _signed_in_with_totp(base, account)
    before = _codes_seed(account)

    _assert_mfa_401(session.post(CODES_PATH, {}))
    assert _codes_seed(account) == before

    _code_reauthenticate(session, secret)
    response = session.post(CODES_PATH, {})
    assert response.status_code == 200, response.content
    assert _codes_seed(account) != before


@CLIENTS
def test_removing_totp_needs_a_two_factor_step(base: str, account: "_User") -> None:
    session, secret = _signed_in_with_totp(base, account)
    before = _authenticators(account)

    _assert_mfa_401(session.delete(TOTP_PATH))
    assert _authenticators(account) == before
    assert has_mfa(account)

    _code_reauthenticate(session, secret)
    response = session.delete(TOTP_PATH)
    assert response.status_code == 200, response.content
    assert not has_mfa(account)


@CLIENTS
def test_adding_a_passkey_needs_a_two_factor_step(base: str, account: "_User") -> None:
    session, secret = _signed_in_with_totp(base, account)
    passkey = new_passkey()
    before = _authenticators(account)

    _assert_mfa_401(session.get(f"{PASSKEY_PATH}?passwordless"))
    _assert_mfa_401(session.post(PASSKEY_PATH, {"name": "Phone", "credential": {}}))
    assert _authenticators(account) == before

    _code_reauthenticate(session, secret)
    response = add(session, passkey)
    assert response.status_code == 200, response.content
    assert Authenticator.objects.filter(
        user_id=account.pk, type=Authenticator.Type.WEBAUTHN
    ).exists()


@CLIENTS
def test_removing_a_passkey_needs_a_two_factor_step(
    base: str, account: "_User"
) -> None:
    passkey = new_passkey()
    added(BROWSER, account, passkey)
    session, secret = _signed_in_with_totp(base, account)
    row = Authenticator.objects.get(
        user_id=account.pk, type=Authenticator.Type.WEBAUTHN
    )
    body = {"authenticators": [public_passkey_id(row)]}

    _assert_mfa_401(session.delete_json(PASSKEY_PATH, body))
    assert Authenticator.objects.filter(pk=row.pk).exists()

    _code_reauthenticate(session, secret)
    response = session.delete_json(PASSKEY_PATH, body)
    assert response.status_code == 200, response.content
    assert not Authenticator.objects.filter(pk=row.pk).exists()


@CLIENTS
def test_adding_totp_to_a_passkey_account_needs_a_two_factor_step(
    base: str, account: "_User"
) -> None:
    passkey = new_passkey()
    session = added(base, account, passkey)
    # The adding session reauthenticated with the password, then enrolled.
    assert session.reauthenticate().status_code == 200
    response = session.get(TOTP_PATH)
    assert response.status_code == 404
    secret = response.json()["meta"]["secret"]

    _assert_mfa_401(session.post(TOTP_PATH, {"code": totp_code(secret)}))
    assert not Authenticator.objects.filter(
        user_id=account.pk, type=Authenticator.Type.TOTP
    ).exists()


@CLIENTS
def test_an_old_two_factor_step_no_longer_counts(base: str, account: "_User") -> None:
    session, secret = _signed_in_with_totp(base, account)
    _code_reauthenticate(session, secret)
    store = session.store()
    records = store[AUTHENTICATION_METHODS_SESSION_KEY]
    for record in records:
        record["at"] -= account_settings.REAUTHENTICATION_TIMEOUT + 1
    store[AUTHENTICATION_METHODS_SESSION_KEY] = records
    store.save()

    response = session.post(CODES_PATH, {})

    assert response.status_code == 401
    assert "mfa_reauthenticate" in _flow_ids(response)


# The chains the rule closes.


@CLIENTS
def test_a_password_cannot_add_a_passkey_and_then_change_the_email(
    base: str, account: "_User"
) -> None:
    session, _ = _signed_in_with_totp(base, account)

    _assert_mfa_401(session.get(f"{PASSKEY_PATH}?passwordless"))
    _assert_mfa_401(session.post(PASSKEY_PATH, {"name": "Phone", "credential": {}}))
    assert not Authenticator.objects.filter(
        user_id=account.pk, type=Authenticator.Type.WEBAUTHN
    ).exists()

    response = session.post("account/email", {"email": NEW})

    assert response.status_code == 401
    assert "mfa_reauthenticate" in _flow_ids(response)
    assert not EmailAddress.objects.filter(email=NEW).exists()


@CLIENTS
def test_a_password_cannot_make_codes_and_then_change_the_email(
    base: str, account: "_User"
) -> None:
    session, _ = _signed_in_with_totp(base, account)

    _assert_mfa_401(session.post(CODES_PATH, {}))
    response = session.post("account/email", {"email": NEW})

    assert response.status_code == 401
    assert not EmailAddress.objects.filter(email=NEW).exists()


@CLIENTS
def test_a_password_cannot_turn_two_factor_off_and_then_change_the_email(
    base: str, account: "_User"
) -> None:
    session, _ = _signed_in_with_totp(base, account)

    _assert_mfa_401(session.delete(TOTP_PATH))
    assert has_mfa(account)
    response = session.post("account/email", {"email": NEW})

    assert response.status_code == 401
    assert not EmailAddress.objects.filter(email=NEW).exists()


# First factor setup keeps the earlier rules.


@CLIENTS
def test_a_first_totp_still_needs_only_the_password(
    base: str, account: "_User"
) -> None:
    session = HeadlessSession(base)
    assert session.login(account.email).status_code == 200
    assert session.reauthenticate().status_code == 200
    secret = session.get(TOTP_PATH).json()["meta"]["secret"]

    response = session.post(TOTP_PATH, {"code": totp_code(secret)})

    assert response.status_code == 200, response.content
    assert has_mfa(account)


@CLIENTS
def test_a_first_passkey_still_needs_only_the_password(
    base: str, account: "_User"
) -> None:
    session = HeadlessSession(base)
    assert session.login(account.email).status_code == 200
    assert session.reauthenticate().status_code == 200
    assert creation_options(session)

    response = add(session, new_passkey())

    assert response.status_code == 200, response.content
    assert has_mfa(account)


@CLIENTS
def test_viewing_codes_and_renaming_are_unchanged(base: str, account: "_User") -> None:
    passkey = new_passkey()
    added(BROWSER, account, passkey)
    session, _ = _signed_in_with_totp(base, account)
    row = Authenticator.objects.get(
        user_id=account.pk, type=Authenticator.Type.WEBAUTHN
    )

    assert session.get(CODES_PATH).status_code == 200
    renamed = session.put_json(
        PASSKEY_PATH, {"id": public_passkey_id(row), "name": "Laptop"}
    )
    assert renamed.status_code == 200, renamed.content


# Unseen recovery codes (owner's decision on #464, 2026-12-05): a password
# reauthentication shows them only within the timeout of when they were made.


def _age_codes(account: "_User") -> None:
    Authenticator.objects.filter(
        user_id=account.pk, type=Authenticator.Type.RECOVERY_CODES
    ).update(
        created_at=timezone.now()
        - timedelta(seconds=account_settings.REAUTHENTICATION_TIMEOUT + 1)
    )


def _codes_unseen(account: "_User") -> bool:
    codes = Authenticator.objects.get(
        user_id=account.pk, type=Authenticator.Type.RECOVERY_CODES
    )
    return not codes.wrap().did_view


@CLIENTS
def test_a_password_shows_codes_just_made_at_enrollment(
    base: str, account: "_User"
) -> None:
    session = HeadlessSession(base)
    assert session.login(account.email).status_code == 200
    assert session.reauthenticate().status_code == 200
    secret = session.get(TOTP_PATH).json()["meta"]["secret"]
    assert session.post(TOTP_PATH, {"code": totp_code(secret)}).status_code == 200

    response = session.get(CODES_PATH)

    assert response.status_code == 200, response.content
    assert len(response.json()["data"]["unused_codes"]) == 10


@CLIENTS
def test_a_password_does_not_show_older_unseen_codes(
    base: str, account: "_User"
) -> None:
    session, _ = _signed_in_with_totp(base, account)
    _age_codes(account)

    response = session.get(CODES_PATH)

    _assert_mfa_401(response)
    assert _codes_unseen(account)


@CLIENTS
def test_a_code_reauthentication_shows_older_unseen_codes(
    base: str, account: "_User"
) -> None:
    session, secret = _signed_in_with_totp(base, account)
    _age_codes(account)
    _code_reauthenticate(session, secret)

    response = session.get(CODES_PATH)

    assert response.status_code == 200, response.content
    assert len(response.json()["data"]["unused_codes"]) == 10


@CLIENTS
def test_a_passkey_reauthentication_shows_older_unseen_codes(
    base: str, account: "_User"
) -> None:
    passkey = new_passkey()
    session = added(base, account, passkey)
    _age_codes(account)
    assert session.reauthenticate().status_code == 200
    _assert_mfa_401(session.get(CODES_PATH))
    reauthenticate_with(session, passkey)

    response = session.get(CODES_PATH)

    assert response.status_code == 200, response.content
    assert len(response.json()["data"]["unused_codes"]) == 10


@CLIENTS
def test_a_recovery_code_does_not_reveal_older_unseen_codes(
    base: str, account: "_User"
) -> None:
    enrollment = enroll_totp(account)
    session = HeadlessSession(base)
    response = session.mfa_login(account.email, totp_code(enrollment.secret))
    assert response.status_code == 200, response.content
    _age_codes(account)
    reauth = session.mfa_reauthenticate(enrollment.recovery_codes[0])
    assert reauth.status_code == 200, reauth.content

    _assert_mfa_401(session.get(CODES_PATH))
    assert _codes_unseen(account)


@CLIENTS
def test_a_password_cannot_read_older_codes_and_then_change_the_email(
    base: str, account: "_User"
) -> None:
    session, _ = _signed_in_with_totp(base, account)
    _age_codes(account)

    _assert_mfa_401(session.get(CODES_PATH))
    response = session.post("account/email", {"email": NEW})

    assert response.status_code == 401
    assert not EmailAddress.objects.filter(email=NEW).exists()
