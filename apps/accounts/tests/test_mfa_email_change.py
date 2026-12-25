"""An Account with two-factor on changes its login email after a recent
two-factor reauthentication (#464, ADR 0105).

allauth refuses to add an address to an Account with MFA while email
verification is by link (``add_email_blocked``). OPEN lifts that refusal
only when the session's latest reauthentication, within
ACCOUNT_REAUTHENTICATION_TIMEOUT, was a two-factor one: a TOTP code, a
recovery code, or a passkey. Otherwise the answer is allauth's 401
reauthentication response, and nothing is added or mailed. Everything
else stays as ADR 0081 and ADR 0084 have it. Made-up data only.
"""

import time
from collections.abc import Iterator
from typing import TYPE_CHECKING, Any

import pytest
from allauth.account import app_settings as account_settings
from allauth.account import signals as account_signals
from allauth.account.internal.flows.login import (
    _AUTHENTICATION_METHODS_USER_SESSION_KEY,
    AUTHENTICATION_METHODS_SESSION_KEY,
)
from allauth.account.models import EmailAddress
from allauth.mfa import signals as mfa_signals
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core import mail
from django.core.exceptions import ValidationError
from django.db.models.signals import post_save

from apps.accounts.mfa import reauthenticated_with_mfa
from apps.accounts.receivers import lift_add_email_block
from apps.accounts.tests.factories import UserFactory, enroll_totp, totp_code
from apps.accounts.tests.headless import (
    APP,
    BROWSER,
    PASSWORD,
    VERIFY_PREFIX,
    HeadlessSession,
    key_from_link,
    link_in_last_mail,
    post,
)
from apps.accounts.tests.passkey_flows import (
    LOGIN_PATH,
    REAUTHENTICATE_PATH,
    added,
    new_passkey,
    request_options,
    use_passkey_settings,
)
from apps.emails.models import QueuedEmail

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

pytestmark = pytest.mark.django_db

NEW = "two.factor.new@example.org"
OTHER = "two.factor.other@example.org"
EMAIL_CHANGED = "accounts/email/email_changed"
CLIENTS = pytest.mark.parametrize("base", [APP, BROWSER])


@pytest.fixture(autouse=True)
def _passkey_settings(settings: Any) -> None:
    use_passkey_settings(settings)


@pytest.fixture
def account() -> "_User":
    """A made-up Account with a verified login address."""
    account: _User = UserFactory.create(password=PASSWORD)
    EmailAddress.objects.create(
        user=account, email=account.email, verified=True, primary=True
    )
    return account


@pytest.fixture
def queued() -> Iterator[list[tuple[str, str]]]:
    """Every QueuedEmail row created, as (template, recipient)."""
    rows: list[tuple[str, str]] = []

    def record(sender: Any, instance: QueuedEmail, created: bool, **_: Any) -> None:
        if created:
            rows.append((instance.template, instance.to))

    post_save.connect(record, sender=QueuedEmail, dispatch_uid="mfa-email-test")
    yield rows
    post_save.disconnect(sender=QueuedEmail, dispatch_uid="mfa-email-test")


def _totp_session(base: str, account: "_User") -> tuple[HeadlessSession, Any]:
    """A session signed in with the password and a TOTP code."""
    enrollment = enroll_totp(account)
    session = HeadlessSession(base)
    response = session.mfa_login(account.email, totp_code(enrollment.secret))
    assert response.status_code == 200, response.content
    return session, enrollment


def _mfa_reauthenticate(session: HeadlessSession, code: str) -> None:
    response = session.post("auth/2fa/reauthenticate", {"code": code})
    assert response.status_code == 200, response.content


def _assert_mfa_reauthentication_required(response: Any) -> None:
    assert response.status_code == 401, response.content
    body = response.json()
    assert body["meta"]["is_authenticated"] is True
    flow_ids = {flow["id"] for flow in body["data"]["flows"]}
    assert "mfa_reauthenticate" in flow_ids


def _age_records(session: HeadlessSession, seconds: float) -> None:
    """Move every authentication record in the session ``seconds`` back."""
    store = session.store()
    records = store[AUTHENTICATION_METHODS_SESSION_KEY]
    for record in records:
        record["at"] -= seconds
    store[AUTHENTICATION_METHODS_SESSION_KEY] = records
    store.save()


def _nothing_added(account: "_User") -> None:
    assert not EmailAddress.objects.filter(email=NEW).exists()
    assert list(
        EmailAddress.objects.filter(user=account).values_list("email", flat=True)
    ) == [account.email]
    assert [m for m in mail.outbox if NEW in m.to] == []


def _confirm_from_last_mail(base: str) -> Any:
    key = key_from_link(link_in_last_mail(VERIFY_PREFIX), VERIFY_PREFIX)
    confirm = HeadlessSession(base)
    return post(
        confirm.client, f"{base}/auth/email/verify", {"key": key}, **confirm._headers()
    )


def test_the_block_and_the_settings_that_cause_it_stay() -> None:
    assert settings.MFA_ALLOW_UNVERIFIED_EMAIL is False
    assert account_settings.EMAIL_VERIFICATION_BY_CODE_ENABLED is False
    sync_receivers, _ = account_signals._add_email._live_receivers(get_user_model())
    receivers = list(sync_receivers)
    assert lift_add_email_block in receivers
    assert mfa_signals.on_add_email not in receivers


def test_outside_a_request_allauths_refusal_stands(account: "_User") -> None:
    enroll_totp(account)

    with pytest.raises(ValidationError) as raised:
        lift_add_email_block(sender=type(account), email=NEW, user=account)

    assert raised.value.code == "add_email_blocked"


@CLIENTS
def test_a_recent_totp_reauthentication_adds_the_address(
    base: str, account: "_User", queued: list[tuple[str, str]]
) -> None:
    old = account.email
    session, enrollment = _totp_session(base, account)
    _mfa_reauthenticate(session, totp_code(enrollment.secret, 1))
    mail.outbox.clear()

    response = session.post("account/email", {"email": NEW})

    assert response.status_code == 200, response.content
    assert EmailAddress.objects.filter(user=account, email=NEW, verified=False).exists()
    # The old address stays the login until the new one is verified.
    account.refresh_from_db()
    assert account.email == old
    assert [m.to for m in mail.outbox] == [[NEW]]
    assert [row for row in queued if row[0] == EMAIL_CHANGED] == []

    confirmed = _confirm_from_last_mail(base)

    assert confirmed.status_code in (200, 401), confirmed.content
    account.refresh_from_db()
    assert account.email == NEW
    # ADR 0081's notice goes to the old address, once.
    assert [row for row in queued if row[0] == EMAIL_CHANGED] == [(EMAIL_CHANGED, old)]


@CLIENTS
def test_a_recovery_code_reauthentication_counts(base: str, account: "_User") -> None:
    session, enrollment = _totp_session(base, account)
    _mfa_reauthenticate(session, enrollment.recovery_codes[0])

    response = session.post("account/email", {"email": NEW})

    assert response.status_code == 200, response.content
    assert EmailAddress.objects.filter(user=account, email=NEW, verified=False).exists()


@CLIENTS
def test_a_passkey_reauthentication_counts(base: str, account: "_User") -> None:
    passkey = new_passkey()
    added(base, account, passkey)
    session = HeadlessSession(base)
    credential = passkey.sign_in(request_options(session, LOGIN_PATH))
    assert session.post(LOGIN_PATH, {"credential": credential}).status_code == 200
    credential = passkey.sign_in(request_options(session, REAUTHENTICATE_PATH))
    reauthenticated = session.post(REAUTHENTICATE_PATH, {"credential": credential})
    assert reauthenticated.status_code == 200, reauthenticated.content

    response = session.post("account/email", {"email": NEW})

    assert response.status_code == 200, response.content
    assert EmailAddress.objects.filter(user=account, email=NEW, verified=False).exists()


@CLIENTS
def test_a_login_alone_gets_the_reauthentication_401(
    base: str, account: "_User"
) -> None:
    session, _ = _totp_session(base, account)
    mail.outbox.clear()

    response = session.post("account/email", {"email": NEW})

    _assert_mfa_reauthentication_required(response)
    _nothing_added(account)


@CLIENTS
def test_a_password_reauthentication_is_not_enough(base: str, account: "_User") -> None:
    session, _ = _totp_session(base, account)
    assert session.reauthenticate().status_code == 200
    mail.outbox.clear()

    response = session.post("account/email", {"email": NEW})

    _assert_mfa_reauthentication_required(response)
    _nothing_added(account)


@CLIENTS
def test_a_password_reauthentication_after_a_code_is_not_enough(
    base: str, account: "_User"
) -> None:
    session, enrollment = _totp_session(base, account)
    _mfa_reauthenticate(session, totp_code(enrollment.secret, 1))
    assert session.reauthenticate().status_code == 200
    mail.outbox.clear()

    response = session.post("account/email", {"email": NEW})

    _assert_mfa_reauthentication_required(response)
    _nothing_added(account)


@CLIENTS
def test_a_code_reauthentication_older_than_the_timeout_is_refused(
    base: str, account: "_User"
) -> None:
    session, enrollment = _totp_session(base, account)
    _mfa_reauthenticate(session, totp_code(enrollment.secret, 1))
    _age_records(session, account_settings.REAUTHENTICATION_TIMEOUT + 1)
    mail.outbox.clear()

    response = session.post("account/email", {"email": NEW})

    _assert_mfa_reauthentication_required(response)
    _nothing_added(account)


@CLIENTS
def test_an_account_without_two_factor_still_uses_its_password(
    base: str, account: "_User"
) -> None:
    session = HeadlessSession(base)
    assert session.login(account.email).status_code == 200
    refused = session.post("account/email", {"email": NEW})
    assert refused.status_code == 401
    assert session.reauthenticate().status_code == 200

    response = session.post("account/email", {"email": NEW})

    assert response.status_code == 200, response.content
    assert EmailAddress.objects.filter(user=account, email=NEW, verified=False).exists()


@CLIENTS
def test_a_bad_address_still_gets_allauths_400_first(
    base: str, account: "_User"
) -> None:
    session, _ = _totp_session(base, account)

    response = session.post("account/email", {"email": account.email})

    assert response.status_code == 400, response.content
    assert response.json()["errors"][0]["code"] == "duplicate_email"


@CLIENTS
def test_marking_primary_and_removing_are_unchanged(
    base: str, account: "_User"
) -> None:
    EmailAddress.objects.create(user=account, email=OTHER, verified=True)
    session, _ = _totp_session(base, account)

    # Without a reauthentication both are refused, as before.
    patched = session.client.patch(
        f"{base}/account/email",
        {"email": OTHER, "primary": True},
        content_type="application/json",
        headers=session._headers(),
    )
    assert patched.status_code == 401
    assert session.delete_json("account/email", {"email": OTHER}).status_code == 401
    assert EmailAddress.objects.filter(email=OTHER).exists()

    # A password reauthentication is still enough for them (ADR 0084).
    assert session.reauthenticate().status_code == 200
    removed = session.delete_json("account/email", {"email": OTHER})

    assert removed.status_code == 200, removed.content
    assert not EmailAddress.objects.filter(email=OTHER).exists()


@CLIENTS
def test_marking_primary_after_a_password_reauthentication_is_unchanged(
    base: str, account: "_User"
) -> None:
    EmailAddress.objects.create(user=account, email=OTHER, verified=True)
    session, _ = _totp_session(base, account)
    assert session.reauthenticate().status_code == 200

    response = session.client.patch(
        f"{base}/account/email",
        {"email": OTHER, "primary": True},
        content_type="application/json",
        headers=session._headers(),
    )

    assert response.status_code == 200, response.content
    account.refresh_from_db()
    assert account.email == OTHER


def _session_with(account: "_User", records: list[Any]) -> Any:
    from django.contrib.sessions.backends.db import SessionStore

    session = SessionStore()
    session[_AUTHENTICATION_METHODS_USER_SESSION_KEY] = str(account.pk)
    session[AUTHENTICATION_METHODS_SESSION_KEY] = records
    return session


@pytest.mark.parametrize(
    ("records", "expected"),
    [
        ([], False),
        ([{"method": "mfa", "type": "totp", "at": 0.0}], False),  # a login
        ([{"method": "mfa", "reauthenticated": True, "at": "now"}], False),
        ([{"method": "mfa", "reauthenticated": True, "at": float("nan")}], False),
        ([{"method": "mfa", "reauthenticated": True, "at": True}], False),
        ([{"method": "code", "reauthenticated": True, "at": 0.0}], False),
        ([{"method": "mfa", "reauthenticated": True, "at": 0.0}], True),
        (
            [
                {"method": "mfa", "reauthenticated": True, "at": 0.0},
                {"method": "password", "reauthenticated": True, "at": 0.0},
            ],
            False,
        ),
        (
            [
                {"method": "password", "reauthenticated": True, "at": 0.0},
                {"method": "mfa", "reauthenticated": True, "at": 0.0},
            ],
            True,
        ),
        # Just outside and just inside the timeout.
        ([{"method": "mfa", "reauthenticated": True, "at": -1.0}], False),
        ([{"method": "mfa", "reauthenticated": True, "at": 5.0}], True),
        # A record allauth would not count sits between and changes nothing.
        (
            [
                {"method": "mfa", "reauthenticated": True, "at": 0.0},
                {"method": "password", "at": 0.0},
            ],
            True,
        ),
    ],
)
def test_reauthenticated_with_mfa_reads_the_latest_reauthentication(
    account: "_User", records: list[dict[str, Any]], expected: bool
) -> None:
    # 0.0 is now; -1.0 is one second past the timeout; 5.0 is five
    # seconds inside it.
    now = time.time()
    timeout = account_settings.REAUTHENTICATION_TIMEOUT
    offsets = {0.0: 0.0, -1.0: timeout + 1, 5.0: timeout - 5}
    for record in records:
        at = record.get("at")
        if isinstance(at, float) and at in offsets:
            record["at"] = now - offsets[at]

    assert reauthenticated_with_mfa(_session_with(account, records), account) is (
        expected
    )


def test_reauthenticated_with_mfa_ignores_another_accounts_records(
    account: "_User",
) -> None:
    other = UserFactory.create()
    records = [{"method": "mfa", "reauthenticated": True, "at": time.time()}]

    assert reauthenticated_with_mfa(_session_with(other, records), account) is False
