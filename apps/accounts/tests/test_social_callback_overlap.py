"""A provider callback and another request at the same moment (#177,
ADR 0151).

OPEN asked the provider for a token inside the callback's transaction, so
for as long as the provider took, the callback held the session row it had
saved. Another request that needed that row and the Account could wait on
the callback while the callback waited on it, and the database ended one of
them with an error. These tests run the other request while Google's
stand-in answers. It must end without waiting for the callback, or, when it
already holds the Account, the callback waits for it. Made-up data only.
"""

import threading
from collections.abc import Iterator
from typing import Any

import pytest
from allauth.socialaccount.models import SocialAccount
from django.db import connection
from django.urls import reverse

from apps.accounts import admin, session_views
from apps.accounts.sessions import (
    end_sessions_after_password_change,
    end_sessions_by_player,
)
from apps.accounts.tests.admin import staff_with_totp
from apps.accounts.tests.factories import enroll_totp, totp_code
from apps.accounts.tests.google import (
    GOOGLE_SUB,
    FakeGoogle,
    come_back,
    start,
    turn_google_on,
)
from apps.accounts.tests.headless import (
    BROWSER,
    NEW_PASSWORD,
    PASSWORD,
    HeadlessSession,
)
from apps.accounts.tests.passkey_flows import (
    LOGIN_PATH,
    added,
    new_passkey,
    request_options,
    use_passkey_settings,
)
from apps.accounts.tests.social import error_of
from apps.accounts.tests.social_overlap import (
    EMAIL,
    OtherRequest,
    assert_admin_set_password_recorded,
    assert_overtaken,
    either_session_order,
    is_signed_in,
    other_session_id,
    remove_audit_rows,
    same_browser,
    save_session_after,
    signed_in,
    verified_player,
    while_google_answers,
)
from apps.audit.models import AuditAction, AuditEvent
from apps.partners.tests.admin_overlap import in_thread, waits_on_a_lock

pytestmark = pytest.mark.django_db(transaction=True)

CODE_PATH = "auth/2fa/authenticate"


@pytest.fixture(autouse=True)
def _audit_rows_removed(transactional_db: None) -> Iterator[None]:
    yield
    remove_audit_rows()


@pytest.fixture
def fake_google(settings: Any, monkeypatch: pytest.MonkeyPatch) -> FakeGoogle:
    settings.MFA_TOTP_TOLERANCE = 1
    return turn_google_on(settings, monkeypatch)


def _change_password(session: HeadlessSession) -> int:
    passwords = {"current_password": PASSWORD, "new_password": NEW_PASSWORD}
    return int(session.post("account/password/change", passwords).status_code)


def _end_session(session: HeadlessSession, public_id: str) -> int:
    sent = {"sessions": [public_id]}
    return int(session.delete_json("auth/sessions", sent).status_code)


def test_no_transaction_is_open_while_google_is_asked(
    fake_google: FakeGoogle, monkeypatch: pytest.MonkeyPatch
) -> None:
    account = verified_player()
    SocialAccount.objects.create(user=account, provider="google", uid=GOOGLE_SUB)
    session = HeadlessSession(BROWSER)
    state = start(session)["state"]
    open_transaction: list[bool] = []
    while_google_answers(
        monkeypatch,
        fake_google,
        lambda: open_transaction.append(connection.in_atomic_block),
    )

    response = come_back(session, state)

    assert open_transaction == [False]
    assert error_of(response) is None
    assert is_signed_in(session)


def test_a_password_change_ends_a_connect_that_waits_for_google(
    fake_google: FakeGoogle, monkeypatch: pytest.MonkeyPatch
) -> None:
    account = verified_player()
    connecting = signed_in()
    other_device = signed_in()
    state = start(connecting, process="connect")["state"]
    change = OtherRequest(lambda: _change_password(other_device))
    while_google_answers(monkeypatch, fake_google, change.run)

    response = come_back(connecting, state)

    assert change.result() == 200
    assert not change.waited
    assert_overtaken(response)
    assert not SocialAccount.objects.exists()
    account.refresh_from_db()
    assert account.check_password(NEW_PASSWORD)
    assert is_signed_in(other_device)


def test_ending_a_session_ends_its_connect_that_waits_for_google(
    fake_google: FakeGoogle, monkeypatch: pytest.MonkeyPatch
) -> None:
    verified_player()
    connecting = signed_in()
    other_device = signed_in()
    ended = other_session_id(other_device)
    state = start(connecting, process="connect")["state"]
    end = OtherRequest(lambda: _end_session(other_device, ended))
    while_google_answers(monkeypatch, fake_google, end.run)

    response = come_back(connecting, state)

    assert end.result() == 200
    assert not end.waited
    assert_overtaken(response)
    assert not SocialAccount.objects.exists()
    actions = AuditEvent.objects.values_list("action", flat=True)
    assert list(actions).count(AuditAction.SESSION_END) == 1
    assert AuditAction.SOCIAL_CONNECT not in actions
    assert not is_signed_in(connecting)


def test_a_two_factor_code_sent_while_google_is_asked_signs_in(
    fake_google: FakeGoogle, monkeypatch: pytest.MonkeyPatch
) -> None:
    account = verified_player()
    secret = enroll_totp(account).secret
    SocialAccount.objects.create(user=account, provider="google", uid=GOOGLE_SUB)
    session = HeadlessSession(BROWSER)
    assert session.login(EMAIL).status_code == 401
    state = start(session)["state"]
    other_tab = same_browser(session)
    code = OtherRequest(
        lambda: other_tab.post(CODE_PATH, {"code": totp_code(secret)}).status_code
    )
    while_google_answers(monkeypatch, fake_google, code.run)

    response = come_back(session, state)

    assert code.result() == 200
    assert not code.waited
    assert_overtaken(response)
    assert is_signed_in(other_tab)


def test_a_passkey_sign_in_while_google_is_asked_signs_in(
    fake_google: FakeGoogle, monkeypatch: pytest.MonkeyPatch, settings: Any
) -> None:
    use_passkey_settings(settings)
    account = verified_player()
    passkey = new_passkey()
    added(BROWSER, account, passkey)
    SocialAccount.objects.create(user=account, provider="google", uid=GOOGLE_SUB)
    session = HeadlessSession(BROWSER)
    credential = passkey.sign_in(request_options(session, LOGIN_PATH))
    state = start(session)["state"]
    other_tab = same_browser(session)
    passkey_login = OtherRequest(
        lambda: other_tab.post(LOGIN_PATH, {"credential": credential}).status_code
    )
    while_google_answers(monkeypatch, fake_google, passkey_login.run)

    response = come_back(session, state)

    assert passkey_login.result() == 200
    assert not passkey_login.waited
    assert_overtaken(response)
    assert is_signed_in(other_tab)


def test_a_callback_waits_for_the_end_of_its_session_and_is_refused(
    fake_google: FakeGoogle, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The other request deleted the session row and has not committed. It
    holds the Account (#833), so the callback waits for it before it reads
    its session again, and never signs in from a session that ended."""
    account = verified_player()
    SocialAccount.objects.create(user=account, provider="google", uid=GOOGLE_SUB)
    session = signed_in()
    other_device = signed_in()
    ending = other_session_id(other_device)
    state = start(session)["state"]
    deleted = threading.Event()
    deleted_first: list[bool] = []
    callback_waited: list[bool] = []
    ended: list[object] = []
    ends: list[threading.Thread] = []

    def end_then_let_the_callback_wait(*args: Any) -> None:
        end_sessions_by_player(*args)
        deleted.set()
        callback_waited.append(waits_on_a_lock())

    monkeypatch.setattr(
        session_views, "end_sessions_by_player", end_then_let_the_callback_wait
    )

    def end_until_deleted() -> None:
        ends.append(in_thread(lambda: _end_session(other_device, ending), ended))
        deleted_first.append(deleted.wait(timeout=5))

    while_google_answers(monkeypatch, fake_google, end_until_deleted)

    response = come_back(session, state)

    ends[0].join(30)
    assert deleted_first == [True]
    assert ended == [200]
    assert callback_waited == [True]
    assert_overtaken(response)
    assert not is_signed_in(session)


@either_session_order
def test_setting_a_password_and_ending_that_admin_session_deadlock_with_nothing(
    monkeypatch: pytest.MonkeyPatch,
    settings: Any,
    ended_first: bool,
    answers: tuple[int, ...],
) -> None:
    """The admin's set-password page holds the staff Account and the acting
    session's row, so the session's end waits for the Account (#833)."""
    settings.MFA_TOTP_TOLERANCE = 1
    staff, secret = staff_with_totp(is_superuser=True)
    target = verified_player()
    acting = HeadlessSession(BROWSER)
    assert acting.mfa_login(staff.email, totp_code(secret)).status_code == 200
    other_device = HeadlessSession(BROWSER)
    code = totp_code(secret, 1)
    assert other_device.mfa_login(staff.email, code).status_code == 200
    ended = other_session_id(other_device)
    end = OtherRequest(lambda: _end_session(other_device, ended))

    def end_sessions_then_let_the_other_wait(*args: Any) -> None:
        end_sessions_after_password_change(*args)
        end.run()

    monkeypatch.setattr(
        admin,
        "end_sessions_after_password_change",
        end_sessions_then_let_the_other_wait,
    )
    if ended_first:
        save_session_after(monkeypatch, end)
    url = reverse("admin:auth_user_password_change", args=[target.pk])
    passwords = {"password1": NEW_PASSWORD, "password2": NEW_PASSWORD}

    response = acting.client.post(
        url, {"usable_password": "true", **passwords}, headers=acting._headers()
    )

    assert end.result() == 200
    assert end.waited
    assert response.status_code in answers
    target.refresh_from_db()
    assert target.check_password(NEW_PASSWORD)
    assert not is_signed_in(acting)
    assert_admin_set_password_recorded(target)
    assert AuditEvent.objects.filter(action=AuditAction.SESSION_END).count() == 1
