"""One Account cannot read or change another's sign-in details (#978).

Each test drives allauth's headless API as one Account while another has
email addresses, sessions, and two-factor methods of its own, and checks that
the other Account's rows stay as they were. Made-up data only.
"""

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import pytest
from allauth.account import app_settings as account_settings
from allauth.account.models import EmailAddress
from allauth.mfa.models import Authenticator
from allauth.usersessions.models import UserSession
from django.contrib.auth import get_user_model
from django.core import mail
from django.test import Client

from apps.accounts.tests.factories import Enrollment, enroll_totp, totp_code
from apps.accounts.tests.headless import (
    APP,
    BROWSER,
    NEW_PASSWORD,
    PASSWORD,
    RESET_PREFIX,
    VERIFY_PREFIX,
    HeadlessSession,
    key_from_link,
    link_in_last_mail,
    run_on_commit_after_each_request,
)
from apps.accounts.tests.passkey_flows import (
    AUTHENTICATE_PATH,
    LOGIN_PATH,
    REAUTHENTICATE_PATH,
    request_options,
    send_passkey,
    signed_in,
    stored_passkey,
    use_passkey_settings,
    verified_account,
)
from apps.accounts.tests.webauthn import SoftwarePasskey

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

pytestmark = pytest.mark.django_db

RESET = "auth/password/reset"
VERIFY = "auth/email/verify"
TOTP = "account/authenticators/totp"
RECOVERY_CODES = "account/authenticators/recovery-codes"


@pytest.fixture(autouse=True)
def _passkey_settings(settings: Any) -> None:
    use_passkey_settings(settings)


@pytest.fixture(params=[BROWSER, APP], ids=["browser", "app"])
def base(request: pytest.FixtureRequest) -> str:
    return str(request.param)


@dataclass(frozen=True)
class Person:
    """An Account with a second address and every two-factor method."""

    account: "_User"
    second_email: str
    enrollment: Enrollment
    passkey: SoftwarePasskey

    def rows(self) -> list[list[dict[str, Any]]]:
        """Everything of this Account the requests here could change."""
        accounts = get_user_model().objects.filter(pk=self.account.pk)
        return [
            list(accounts.values("email", "password", "is_active")),
            list(
                EmailAddress.objects.filter(user=self.account).order_by("pk").values()
            ),
            list(
                Authenticator.objects.filter(user=self.account).order_by("pk").values()
            ),
        ]


def _person() -> Person:
    account = verified_account()
    second = f"second.{account.email}"
    EmailAddress.objects.create(user=account, email=second, verified=True)
    enrollment = enroll_totp(account)
    return Person(account, second, enrollment, stored_passkey(account))


@pytest.fixture
def me() -> Person:
    return _person()


@pytest.fixture
def other() -> Person:
    return _person()


def _past_the_password(base: str, person: Person) -> HeadlessSession:
    """A login that waits for the second factor."""
    session = HeadlessSession(base)
    assert session.login(person.account.email).status_code == 401
    assert session.get("auth/session").status_code == 401
    return session


def _signed_in_with_mfa(base: str, person: Person) -> HeadlessSession:
    """Signed in with a recovery code, so the TOTP code is still unused."""
    session = HeadlessSession(base)
    code = person.enrollment.recovery_codes[0]
    assert session.mfa_login(person.account.email, code).status_code == 200
    return session


def _credential_ids(options: dict[str, Any]) -> list[str]:
    allowed = options["publicKey"].get("allowCredentials") or []
    return [credential["id"] for credential in allowed]


# Sessions and the password.


def test_the_session_list_leaves_out_other_accounts(base: str) -> None:
    mine, theirs = verified_account(), verified_account()
    signed_in(base, theirs)
    session = signed_in(base, mine)

    listed = session.get("auth/sessions").json()["data"]

    assert [item["is_current"] for item in listed] == [True]
    assert UserSession.objects.filter(user=theirs).count() == 1


def test_a_password_change_leaves_other_accounts(base: str) -> None:
    mine, theirs = verified_account(), verified_account()
    their_session = signed_in(base, theirs)
    before = theirs.password

    response = signed_in(base, mine).post(
        "account/password/change",
        {"current_password": PASSWORD, "new_password": NEW_PASSWORD},
    )

    assert response.status_code == 200
    mine.refresh_from_db()
    theirs.refresh_from_db()
    assert mine.check_password(NEW_PASSWORD)
    assert theirs.password == before
    assert their_session.get("auth/session").status_code == 200


# The emailed keys.


def _read(base: str, path: str, header: str, key: str) -> Any:
    return Client().get(f"{base}/{path}", headers={header: key})


def _changed(key: str) -> str:
    return f"{key[:-1]}{'a' if key[-1] != 'a' else 'b'}"


def _reset_key(base: str, account: "_User") -> str:
    HeadlessSession(base).post("auth/password/request", {"email": account.email})
    return key_from_link(link_in_last_mail(RESET_PREFIX), RESET_PREFIX)


def test_a_reset_key_shows_only_its_own_account(base: str) -> None:
    mine, theirs = verified_account(), verified_account()
    my_key, their_key = _reset_key(base, mine), _reset_key(base, theirs)
    their_id = their_key.partition("-")[0]
    my_token = my_key.partition("-")[2]
    header = "X-Password-Reset-Key"

    shown = _read(base, RESET, header, my_key)

    assert shown.status_code == 200
    assert mine.email in shown.content.decode()
    # A changed key, and a key of one Account with the other's ID.
    for key in (_changed(their_key), f"{their_id}-{my_token}"):
        refused = _read(base, RESET, header, key)
        assert refused.status_code == 400
        assert theirs.email not in refused.content.decode()


def test_a_changed_verification_key_shows_nothing(base: str) -> None:
    email = "key.player@example.org"
    assert HeadlessSession(base).signup(email).status_code == 401
    key = key_from_link(link_in_last_mail(VERIFY_PREFIX), VERIFY_PREFIX)
    header = "X-Email-Verification-Key"

    shown = _read(base, VERIFY, header, key)
    refused = _read(base, VERIFY, header, _changed(key))

    assert shown.status_code == 200
    assert email in shown.content.decode()
    assert refused.status_code == 400
    assert email not in refused.content.decode()


# Email addresses.


def test_the_email_list_leaves_out_other_accounts(
    base: str, me: Person, other: Person
) -> None:
    response = _signed_in_with_mfa(base, me).get("account/email")

    assert response.status_code == 200
    listed = {item["email"] for item in response.json()["data"]}
    assert listed == {me.account.email, me.second_email}


@pytest.mark.parametrize("method", ["PUT", "PATCH", "DELETE"])
def test_another_accounts_address_is_refused(
    base: str, method: str, me: Person, other: Person
) -> None:
    EmailAddress.objects.filter(email__startswith="second.").update(
        # Only an unverified address is sent a new link.
        verified=method != "PUT"
    )
    session = _signed_in_with_mfa(base, me)
    code = totp_code(me.enrollment.secret)
    assert session.mfa_reauthenticate(code).status_code == 200
    before = other.rows()
    mail.outbox.clear()

    def send(email: str) -> Any:
        return session.client.generic(
            method,
            f"{base}/account/email",
            f'{{"email": "{email}", "primary": true}}',
            content_type="application/json",
            headers=session._headers(),
        )

    for email in (other.second_email, other.account.email):
        assert send(email).status_code == 400
    assert other.rows() == before
    assert mail.outbox == []
    # The same request with the caller's own address goes through.
    assert send(me.second_email).status_code == 200


# Two-factor methods.


def test_the_method_list_leaves_out_other_accounts(base: str, other: Person) -> None:
    mine = verified_account()

    response = signed_in(base, mine).get("account/authenticators")

    assert response.status_code == 200
    assert response.json()["data"] == []
    assert Authenticator.objects.filter(user=other.account).count() == 3


def test_changing_my_methods_leaves_other_accounts(base: str, other: Person) -> None:
    mine = verified_account()
    session = signed_in(base, mine)
    before = other.rows()

    setup = session.get(TOTP)
    assert setup.status_code == 404
    secret = setup.json()["meta"]["secret"]
    assert secret != other.enrollment.secret
    added = session.post(TOTP, {"code": totp_code(secret)})
    assert added.status_code == 200, added.content
    read = session.get(RECOVERY_CODES)
    assert read.status_code == 200
    codes = read.json()["data"]["unused_codes"]
    assert not set(codes) & set(other.enrollment.recovery_codes)
    assert session.mfa_reauthenticate(codes[0]).status_code == 200
    assert session.post(RECOVERY_CODES, {}).status_code == 200
    assert session.delete(TOTP).status_code == 200

    assert not Authenticator.objects.filter(user=mine, type="totp").exists()
    assert other.rows() == before


def _foreign_codes(other: Person) -> list[str]:
    return [totp_code(other.enrollment.secret), other.enrollment.recovery_codes[0]]


def test_another_accounts_code_does_not_finish_a_login(
    base: str, me: Person, other: Person
) -> None:
    before = other.rows()
    session = _past_the_password(base, me)

    for code in _foreign_codes(other):
        response = session.post("auth/2fa/authenticate", {"code": code})
        assert response.status_code == 400
        assert session.get("auth/session").status_code == 401

    assert other.rows() == before
    own = session.post(
        "auth/2fa/authenticate", {"code": totp_code(me.enrollment.secret)}
    )
    assert own.status_code == 200


def test_another_accounts_code_does_not_reauthenticate(
    base: str, me: Person, other: Person
) -> None:
    before = other.rows()
    session = _signed_in_with_mfa(base, me)

    for code in _foreign_codes(other):
        assert session.mfa_reauthenticate(code).status_code == 400

    assert other.rows() == before
    own = session.mfa_reauthenticate(totp_code(me.enrollment.secret))
    assert own.status_code == 200


def test_another_accounts_passkey_does_not_finish_a_login(
    base: str, me: Person, other: Person
) -> None:
    before = other.rows()
    session = _past_the_password(base, me)

    offered = _credential_ids(request_options(session, AUTHENTICATE_PATH))
    foreign = send_passkey(session, AUTHENTICATE_PATH, other.passkey)

    assert offered == [me.passkey.id]
    assert foreign.status_code == 400
    assert session.get("auth/session").status_code == 401
    assert other.rows() == before
    assert send_passkey(session, AUTHENTICATE_PATH, me.passkey).status_code == 200


def test_another_accounts_passkey_does_not_reauthenticate(
    base: str, me: Person, other: Person
) -> None:
    before = other.rows()
    session = _signed_in_with_mfa(base, me)

    offered = _credential_ids(request_options(session, REAUTHENTICATE_PATH))
    foreign = send_passkey(session, REAUTHENTICATE_PATH, other.passkey)

    assert offered == [me.passkey.id]
    assert foreign.status_code == 400
    assert other.rows() == before
    assert send_passkey(session, REAUTHENTICATE_PATH, me.passkey).status_code == 200


def test_the_passkey_login_challenge_names_no_passkey(base: str, other: Person) -> None:
    options = request_options(HeadlessSession(base), LOGIN_PATH)

    assert _credential_ids(options) == []


# Steps OPEN has turned off.


# Each test brings the caller to the point where the step would act if its
# setting were on, and then checks the exact answer and that nothing is mailed.


@pytest.fixture
def _mail_on_commit(monkeypatch: pytest.MonkeyPatch) -> None:
    run_on_commit_after_each_request(monkeypatch)


@pytest.mark.usefixtures("_mail_on_commit")
def test_a_waiting_signup_gets_no_verification_code(base: str) -> None:
    session = HeadlessSession(base)
    assert session.signup().status_code == 401
    # The signup itself mails a link.
    link_in_last_mail(VERIFY_PREFIX)
    mail.outbox.clear()

    assert session.post("auth/email/verify/resend", {}).status_code == 409

    assert mail.outbox == []
    assert session.get("auth/session").status_code == 401


@pytest.mark.usefixtures("_mail_on_commit")
def test_a_login_asks_for_no_emailed_code(base: str) -> None:
    account = verified_account()
    signed_out, session = HeadlessSession(base), HeadlessSession(base)

    asked = Client().post(
        f"{base}/auth/code/request",
        {"email": account.email},
        content_type="application/json",
    )
    assert asked.status_code == 404
    # No code is asked for after the password either.
    assert session.login(account.email).status_code == 200

    for caller in (signed_out, session):
        response = caller.post("auth/code/confirm", {"code": "ABC123"})
        assert response.status_code == 409
    assert signed_out.get("auth/session").status_code == 401
    assert mail.outbox == []
    assert not account_settings.LOGIN_BY_CODE_ENABLED


@pytest.mark.usefixtures("_mail_on_commit")
def test_a_reauthentication_sends_no_code(base: str) -> None:
    account = verified_account()
    session = HeadlessSession(base)
    assert session.login(account.email).status_code == 200

    for step, body in (("request", {"email": account.email}), ("resend", {})):
        response = session.post(f"auth/reauthenticate/code/{step}", body)
        assert response.status_code == 403

    signed_out = HeadlessSession(base).post("auth/reauthenticate/code/resend", {})
    assert signed_out.status_code == 401
    assert mail.outbox == []


def test_no_refresh_token_is_accepted() -> None:
    session = signed_in(APP, verified_account())

    for token in (str(session.token), "made-up"):
        response = Client().post(
            f"{APP}/tokens/refresh",
            {"refresh_token": token},
            content_type="application/json",
        )
        assert response.status_code == 400
        assert "data" not in response.json()
