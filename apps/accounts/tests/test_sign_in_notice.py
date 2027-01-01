"""The email that tells a player how they sign in has changed (#976, ADR
0182).

One action queues one email to the Account's login address once it
commits, whatever the action changed: ``accounts/email/sign_in_changed``.
It lists each change, holds no link and nothing that helps an attacker,
and goes only to an active Account. Made-up data only.
"""

import logging
import re
from collections.abc import Iterator
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from allauth.account import app_settings as account_settings
from allauth.account.models import EmailAddress
from allauth.core.exceptions import ReauthenticationRequired
from allauth.socialaccount.models import SocialAccount
from django.conf import settings as django_settings
from django.core import mail
from django.core.cache import cache
from django.core.mail import EmailMultiAlternatives
from django.db import transaction
from django.db.models.signals import post_save
from django.urls import reverse

from apps.accounts import mfa_views, sign_in_notice
from apps.accounts.deletion import delete_account
from apps.accounts.passkeys import remove_lost_method
from apps.accounts.sign_in_methods import (
    SignInMethodChange,
    report_sign_in_change,
    sign_in_method_changed,
)
from apps.accounts.sign_in_notice import (
    SIGN_IN_CHANGED,
    Change,
    one_notice,
    render_sign_in_notice,
)
from apps.accounts.tests.admin import sign_in_to_admin, staff_with_totp
from apps.accounts.tests.factories import UserFactory, enroll_totp, totp_code
from apps.accounts.tests.headless import (
    APP,
    BROWSER,
    NEW_PASSWORD,
    PASSWORD,
    SIGNUP_DETAILS,
    VERIFY_PREFIX,
    HeadlessSession,
    key_from_link,
    link_in_last_mail,
    signup,
    verify_from_last_mail,
)
from apps.accounts.tests.passkey_flows import (
    add,
    new_passkey,
    passkeys,
    signed_in,
    stored_passkey,
    use_passkey_settings,
    verified_account,
)
from apps.accounts.tests.sign_in_changes import (
    CHANGES,
    CODES_PATH,
    TOTP_PATH,
    past_passkey,
    ready,
    remove_every_passkey,
    reset_key,
)
from apps.accounts.tests.social import provider_login
from apps.emails.models import QueuedEmail
from apps.emails.tests.hygiene import assert_clean_message, assert_clean_template
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

C = SignInMethodChange
CONTACT = "security@example.org"
SUBJECT = "Your OPEN sign-in details changed"
USER_AGENT = "Made-up Browser/7.0"
IP = "203.0.113.42"
AT = datetime(2026, 11, 2, 14, 5, tzinfo=UTC)
TEMPLATES = Path(django_settings.BASE_DIR) / "templates" / "accounts" / "email"
SENTENCES = {
    "password_changed": "Your password was changed.",
    "password_set": "A password was added to your account.",
    "password_reset": "Your password was reset.",
    "totp_added": "An authenticator app was added.",
    "totp_removed": "Your authenticator app was removed.",
    "passkey_added": "A passkey was added.",
    "passkey_removed": "A passkey was removed.",
    "recovery_codes_made": (
        "New recovery codes were made. The old ones no longer work."
    ),
    "provider_connected": (
        "A Dummy account was connected. It can now sign in to your OPEN account."
    ),
    "provider_disconnected": "A Dummy account was disconnected.",
}
SET = {
    "usable_password": "true",
    "password1": NEW_PASSWORD,
    "password2": NEW_PASSWORD,
}


class MadeUpFailure(RuntimeError):
    pass


@pytest.fixture(autouse=True)
def _settings(settings: Any) -> None:
    use_passkey_settings(settings)
    settings.SECURITY_TXT_CONTACT = f"mailto:{CONTACT}"


@pytest.fixture
def queued() -> Iterator[list[tuple[str, str]]]:
    """Every QueuedEmail row created, as (template, recipient)."""
    rows: list[tuple[str, str]] = []

    def record(sender: Any, instance: QueuedEmail, created: bool, **_: Any) -> None:
        if created:
            rows.append((instance.template, instance.to))

    post_save.connect(record, sender=QueuedEmail, dispatch_uid="sign-in-test")
    yield rows
    post_save.disconnect(sender=QueuedEmail, dispatch_uid="sign-in-test")


def _lines(message: Any) -> list[str]:
    """The sentences between the opening line and the advice."""
    paragraphs = str(message.body).split("\n\n")
    first = next(i for i, p in enumerate(paragraphs) if p.startswith("The way you"))
    last = next(i for i, p in enumerate(paragraphs) if p.startswith("If you"))
    return paragraphs[first + 1 : last]


def _only_mail() -> Any:
    [message] = mail.outbox
    return message


@pytest.mark.parametrize(("name", "base"), CHANGES)
def test_each_change_sends_one_email_that_names_it(
    name: str, base: str, queued: list[tuple[str, str]]
) -> None:
    change = ready(name, base)
    header = django_settings.CLIENT_IP_HEADER.upper().replace("-", "_")
    change.session.client.defaults |= {
        "HTTP_USER_AGENT": USER_AGENT,
        f"HTTP_{header}": IP,
    }
    queued.clear()
    mail.outbox.clear()

    change.act()

    assert queued == [(SIGN_IN_CHANGED, change.account.email)]
    message = _only_mail()
    assert message.to == [change.account.email]
    assert message.subject == SUBJECT
    assert _lines(message) == [SENTENCES[name]]
    assert account_settings.EMAIL_NOTIFICATIONS is False
    assert isinstance(message, EmailMultiAlternatives)
    body, html = str(message.body), str(message.alternatives[0][0])
    assert SENTENCES[name] in html
    leaks = [
        change.account.email,
        IP,
        USER_AGENT,
        "Made-up Browser",
        "testserver",
        *change.secrets,
    ]
    if name.startswith("passkey"):
        leaks.append("Phone")
    for text in (str(message.subject), body, html):
        for leaked in leaks:
            assert leaked not in text
        assert "http" not in text
        assert "href" not in text
    for text in (body, html):
        assert re.search(r"\d{1,2} \w+ \d{4} at \d{2}:\d{2} UTC", text)
        assert "If you made this change, there is nothing to do." in text
        assert f"contact OPEN at {CONTACT} right away." in text
        assert "mailto" not in text
    assert_clean_message(message)


@pytest.mark.parametrize("base", [APP, BROWSER])
def test_a_reset_that_removes_methods_sends_one_email_for_all(
    base: str, queued: list[tuple[str, str]]
) -> None:
    account = verified_account()
    for _ in range(2):
        stored_passkey(account)
    for uid in ("5151", "6262"):
        SocialAccount.objects.create(user=account, provider="dummy", uid=uid)
    session = HeadlessSession(base)
    key = reset_key(session, account)
    queued.clear()
    mail.outbox.clear()

    session.post("auth/password/reset", {"key": key, "password": NEW_PASSWORD})

    assert queued == [(SIGN_IN_CHANGED, account.email)]
    assert _lines(_only_mail()) == [
        "Your password was reset.",
        "2 passkeys were removed.",
        "2 Dummy accounts were disconnected.",
    ]


@pytest.mark.parametrize("base", [APP, BROWSER])
def test_two_passkeys_removed_in_one_request_send_one_email(
    base: str, queued: list[tuple[str, str]]
) -> None:
    account = verified_account()
    session = past_passkey(base, account, count=2)
    queued.clear()
    mail.outbox.clear()

    assert remove_every_passkey(session, account).status_code == 200

    assert queued == [(SIGN_IN_CHANGED, account.email)]
    assert _lines(_only_mail()) == ["2 passkeys were removed."]


@pytest.mark.parametrize("base", [APP, BROWSER])
def test_a_whole_setup_fits_inside_the_limit(base: str) -> None:
    account = verified_account()
    session = signed_in(base, account)
    mail.outbox.clear()
    secret: str = session.get(TOTP_PATH).json()["meta"]["secret"]

    answers = [session.post(TOTP_PATH, {"code": totp_code(secret)})]
    assert session.mfa_reauthenticate(totp_code(secret, 1)).status_code == 200
    answers += [add(session, new_passkey()) for _ in range(5)]
    for _ in range(3):
        answers.append(session.post(CODES_PATH, {}))
    answers.append(remove_every_passkey(session, account))
    answers.append(session.delete(TOTP_PATH))

    assert {answer.status_code for answer in answers} == {200}
    assert len(mail.outbox) == len(answers) == 11


@pytest.mark.parametrize("base", [APP, BROWSER])
def test_a_change_of_address_sends_only_its_own_notice(
    base: str, queued: list[tuple[str, str]]
) -> None:
    account = verified_account()
    old, new = account.email, "sign.in.new@example.org"
    session = signed_in(base, account)
    queued.clear()
    assert session.post("account/email", {"email": new}).status_code == 200
    key = key_from_link(link_in_last_mail(VERIFY_PREFIX), VERIFY_PREFIX)

    HeadlessSession(base).post("auth/email/verify", {"key": key})

    account.refresh_from_db()
    assert account.email == new
    assert [row for row in queued if row[1] == old] == [
        ("accounts/email/email_changed", old)
    ]
    assert SIGN_IN_CHANGED not in [template for template, _ in queued]


@pytest.mark.parametrize("base", [APP, BROWSER])
def test_an_email_sign_up_sends_no_notice(
    base: str, queued: list[tuple[str, str]]
) -> None:
    email = "sign.in.fresh@example.org"
    session = HeadlessSession(base)
    signup(session.client, base, email, **session._headers())
    verify_from_last_mail(session.client, base, **session._headers())
    cache.clear()

    assert HeadlessSession(base).login(email).status_code == 200

    assert SIGN_IN_CHANGED not in [template for template, _ in queued]


def test_a_provider_sign_up_sends_no_notice(queued: list[tuple[str, str]]) -> None:
    email = "sign.in.provider@example.org"
    session = HeadlessSession(BROWSER)
    provider_login(session, email=email, verified=True)

    response = session.post("auth/provider/signup", {"email": email, **SIGNUP_DETAILS})

    assert response.status_code == 200, response.content
    assert SocialAccount.objects.filter(user__email=email).exists()
    assert SIGN_IN_CHANGED not in [template for template, _ in queued]


def test_refused_requests_send_nothing(queued: list[tuple[str, str]]) -> None:
    account = verified_account()
    session = HeadlessSession(BROWSER)
    key = reset_key(session, account)
    used = {"key": key, "password": NEW_PASSWORD}
    assert session.post("auth/password/reset", used).status_code == 401
    cache.clear()
    assert session.login(account.email, NEW_PASSWORD).status_code == 200
    queued.clear()

    again = HeadlessSession(BROWSER).post("auth/password/reset", used)
    wrong = session.post(
        "account/password/change",
        {"current_password": PASSWORD, "new_password": "third-made-up-Passw0rd-3"},
    )

    assert (again.status_code, wrong.status_code) == (400, 400)
    assert queued == []


@pytest.mark.parametrize(
    ("name", "base"),
    [(n, b) for n, b in CHANGES if b == BROWSER],
)
def test_a_change_that_rolls_back_sends_nothing(
    name: str, base: str, queued: list[tuple[str, str]]
) -> None:
    change = ready(name, base)
    queued.clear()

    def refuse(sender: Any, **kwargs: Any) -> None:
        raise MadeUpFailure

    # Connected last, so it runs once the email's receiver noted the change.
    sign_in_method_changed.connect(refuse, dispatch_uid="refuse-test")
    try:
        with pytest.raises(MadeUpFailure):
            change.act()
    finally:
        sign_in_method_changed.disconnect(dispatch_uid="refuse-test")

    assert queued == []
    assert sign_in_notice._collecting.get() is None


def test_a_removal_refused_inside_its_savepoint_sends_nothing(
    queued: list[tuple[str, str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    account = verified_account()
    session = past_passkey(BROWSER, account)
    queued.clear()

    def refuse(*args: Any, **kwargs: Any) -> None:
        raise ReauthenticationRequired

    # After allauth deleted the passkey and sent its signal.
    monkeypatch.setattr(mfa_views, "end_other_sessions", refuse)

    assert remove_every_passkey(session, account).status_code == 401

    assert len(passkeys(account)) == 1
    assert queued == []
    assert sign_in_notice._collecting.get() is None


@pytest.mark.parametrize(("name", "base"), CHANGES)
def test_a_failure_to_queue_never_fails_the_change(
    name: str,
    base: str,
    queued: list[tuple[str, str]],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    usual = ready(name, base).act().status_code
    cache.clear()
    SocialAccount.objects.all().delete()
    change = ready(name, base)
    queued.clear()

    def fail(*args: Any, **kwargs: Any) -> None:
        raise MadeUpFailure(f"made-up failure for {change.account.email}")

    monkeypatch.setattr(sign_in_notice, "queue_email", fail)

    with caplog.at_level(logging.ERROR, logger=sign_in_notice.__name__):
        response = change.act()

    assert response.status_code == usual
    assert queued == []
    records = [r for r in caplog.records if r.name == sign_in_notice.__name__]
    assert [r.getMessage() for r in records] == [
        "Could not queue a sign-in change notice (MadeUpFailure)."
    ]
    assert records[0].exc_info is None


def _report(account: Any, change: SignInMethodChange, **values: Any) -> None:
    with transaction.atomic():
        report_sign_in_change(account.pk, change, **values)


def test_one_notice_keeps_nothing_a_rolled_back_savepoint_noted(
    queued: list[tuple[str, str]], django_capture_on_commit_callbacks: Any
) -> None:
    account = verified_account()

    with (
        django_capture_on_commit_callbacks(execute=True),
        transaction.atomic(),
        one_notice(),
    ):
        _report(account, C.PASSWORD_RESET)
        with suppress(MadeUpFailure), transaction.atomic():
            _report(account, C.PASSKEY_REMOVED)
            raise MadeUpFailure

    assert queued == [(SIGN_IN_CHANGED, account.email)]
    assert _lines(_only_mail()) == ["Your password was reset."]


def test_one_notice_leaves_nothing_behind_after_an_exception(
    queued: list[tuple[str, str]], django_capture_on_commit_callbacks: Any
) -> None:
    account = verified_account()

    with django_capture_on_commit_callbacks(execute=True):
        with suppress(MadeUpFailure), transaction.atomic(), one_notice():
            _report(account, C.PASSWORD_RESET)
            raise MadeUpFailure
        _report(account, C.TOTP_ADDED)

    assert queued == [(SIGN_IN_CHANGED, account.email)]
    assert _lines(_only_mail()) == ["An authenticator app was added."]


def test_one_notice_sends_one_email_to_each_account(
    queued: list[tuple[str, str]], django_capture_on_commit_callbacks: Any
) -> None:
    one, other = verified_account(), verified_account()

    with (
        django_capture_on_commit_callbacks(execute=True),
        transaction.atomic(),
        one_notice(),
    ):
        _report(one, C.PASSWORD_RESET)
        _report(other, C.TOTP_ADDED)
        _report(one, C.PASSKEY_REMOVED)

    assert queued == [(SIGN_IN_CHANGED, one.email), (SIGN_IN_CHANGED, other.email)]


def test_the_email_goes_to_the_login_address_at_commit(
    queued: list[tuple[str, str]], django_capture_on_commit_callbacks: Any
) -> None:
    account = verified_account()

    with django_capture_on_commit_callbacks(execute=True), transaction.atomic():
        _report(account, C.PASSWORD_CHANGED)
        account.email = "sign.in.moved@example.org"
        account.save()
        EmailAddress.objects.create(user=account, email=account.email, verified=True)

    assert (SIGN_IN_CHANGED, "sign.in.moved@example.org") in queued


@pytest.mark.parametrize("base", [APP, BROWSER])
def test_a_reset_is_mailed_to_the_address_that_got_its_key(base: str) -> None:
    change = ready("password_reset", base)
    stored_passkey(change.account)
    EmailAddress.objects.filter(user=change.account).update(verified=False)
    mail.outbox.clear()

    change.act()

    message = _only_mail()
    assert message.to == [change.account.email]
    assert _lines(message) == ["Your password was reset.", "A passkey was removed."]


def test_an_inactive_account_gets_no_email(
    queued: list[tuple[str, str]], django_capture_on_commit_callbacks: Any
) -> None:
    account = verified_account(is_active=False)

    with django_capture_on_commit_callbacks(execute=True):
        _report(account, C.PASSWORD_CHANGED)
        report_sign_in_change(0, C.PASSWORD_CHANGED)

    assert queued == []


def test_account_deletion_sends_no_email(
    queued: list[tuple[str, str]], django_capture_on_commit_callbacks: Any
) -> None:
    account = verified_account()
    PlayerFactory.create(account=account)
    enroll_totp(account)
    stored_passkey(account)
    SocialAccount.objects.create(user=account, provider="dummy", uid="5151")

    with django_capture_on_commit_callbacks(execute=True):
        delete_account(account, actor=account)

    assert SIGN_IN_CHANGED not in [template for template, _ in queued]


# Changes that OPEN staff make.


def _set_by_staff(target: Any, data: dict[str, str]) -> None:
    staff, secret = staff_with_totp(is_superuser=True)
    session = sign_in_to_admin(staff, secret)
    mail.outbox.clear()
    response = session.client.post(
        reverse("admin:auth_user_password_change", args=[target.pk]),
        data,
        headers=session._headers(),
    )
    assert response.status_code == 302


@pytest.mark.parametrize(
    ("data", "sentence"),
    [
        (SET, "OPEN staff set a new password for your account."),
        (
            {"usable_password": "false", "unset-password": "1"},
            "OPEN staff turned off your password.",
        ),
    ],
)
def test_a_password_staff_set_tells_the_player_who(
    data: dict[str, str], sentence: str
) -> None:
    target = verified_account()

    _set_by_staff(target, data)

    message = _only_mail()
    assert message.to == [target.email]
    assert _lines(message) == [sentence]
    body = str(message.body)
    assert "If you asked OPEN for this change, there is nothing to do." in body
    assert f"If you did not ask for it, contact OPEN at {CONTACT}" in body
    assert "If you made this change" not in body


@pytest.mark.parametrize("state", ["unverified", "no row", "inactive"])
def test_a_staff_change_goes_only_to_a_verified_address(state: str) -> None:
    target = UserFactory.create() if state == "no row" else verified_account()
    if state == "unverified":
        EmailAddress.objects.filter(user=target).update(verified=False)
    elif state == "inactive":
        target.is_active = False
        target.save()

    _set_by_staff(target, SET)

    assert mail.outbox == []


def test_a_verified_row_in_another_case_counts() -> None:
    target = verified_account()
    EmailAddress.objects.filter(user=target).update(email=target.email.upper())

    _set_by_staff(target, SET)

    assert _only_mail().to == [target.email]


@pytest.mark.parametrize("page", ["own", "set"])
def test_a_staff_members_own_change_reads_as_their_own(page: str) -> None:
    staff, secret = staff_with_totp(is_superuser=True)
    session = sign_in_to_admin(staff, secret)
    mail.outbox.clear()
    own = {
        "old_password": PASSWORD,
        "new_password1": NEW_PASSWORD,
        "new_password2": NEW_PASSWORD,
    }
    url, data = {
        "own": (reverse("admin:password_change"), own),
        "set": (reverse("admin:auth_user_password_change", args=[staff.pk]), SET),
    }[page]

    session.client.post(url, data, headers=session._headers())

    message = _only_mail()
    assert message.to == [staff.email]
    assert _lines(message) == ["Your password was changed."]


@pytest.mark.parametrize(
    ("kind", "count", "sentence"),
    [
        ("totp", 1, "OPEN staff removed your authenticator app."),
        ("webauthn", 1, "OPEN staff removed a passkey from your account."),
        ("webauthn", 2, "OPEN staff removed 2 passkeys from your account."),
    ],
)
def test_a_lost_method_removed_at_the_console_sends_one_email(
    kind: str,
    count: int,
    sentence: str,
    django_capture_on_commit_callbacks: Any,
) -> None:
    account = verified_account(is_staff=True, mfa=False)
    for _ in range(count):
        if kind == "totp":
            enroll_totp(account)
        else:
            stored_passkey(account)

    with django_capture_on_commit_callbacks(execute=True):
        remove_lost_method(account.pk, kind, "A made-up reason")

    message = _only_mail()
    assert message.to == [account.email]
    assert _lines(message) == [sentence]


# The text.


@pytest.mark.parametrize(
    ("changes", "lines"),
    [
        ([Change(C.PASSWORD_TURNED_OFF)], ["Your password was turned off."]),
        (
            [Change(C.PROVIDER_CONNECTED, "google")],
            [
                "A Google account was connected. "
                "It can now sign in to your OPEN account."
            ],
        ),
        # A provider whose app is not installed.
        (
            [Change(C.PROVIDER_DISCONNECTED, "madeup")],
            ["A Madeup account was disconnected."],
        ),
        # The enum's order, each provider apart.
        (
            [
                Change(C.PROVIDER_DISCONNECTED, "google"),
                Change(C.PROVIDER_DISCONNECTED, "dummy"),
                Change(C.PROVIDER_DISCONNECTED, "google"),
                Change(C.PASSWORD_RESET),
            ],
            [
                "Your password was reset.",
                "2 Google accounts were disconnected.",
                "A Dummy account was disconnected.",
            ],
        ),
    ],
)
def test_the_sentences(changes: list[Change], lines: list[str]) -> None:
    message = render_sign_in_notice("someone@example.org", changes, at=AT)

    assert message.to == ["someone@example.org"]
    assert "changed on 2 November 2026 at 14:05 UTC." in str(message.body)
    assert _lines(message) == lines
    assert_clean_message(message)


def test_every_change_has_a_sentence_by_the_player_and_by_staff() -> None:
    for by_staff in (False, True):
        changes = [Change(change, "dummy", by_staff) for change in C]

        message = render_sign_in_notice("someone@example.org", changes, at=AT)

        lines = _lines(message)
        assert len(lines) == len(set(lines)) == len(C)
        assert all(line.endswith(".") for line in lines)


def test_the_templates_are_clean() -> None:
    files = sorted(TEMPLATES.glob("sign_in_changed_*"))

    assert [f.name for f in files] == [
        "sign_in_changed_message.html",
        "sign_in_changed_message.txt",
        "sign_in_changed_subject.txt",
    ]
    for path in files:
        assert_clean_template(path)
