"""Setting another Account's password in the admin takes the staff member's
Account before their session (issue #833).

Django gives the staff member's session a new key on every set password, so
the page deleted that session's row first and needed the staff Account only
at commit, for the Audit Events' foreign keys. Removing a two-factor method
holds that Account and then ends the same session, so the database ended one
of the two with an error. A session ended from the list at that moment was
recorded as ended and lived on under its new key. The other request runs
here in a real transaction of its own. Made-up data only.
"""

from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any

import pytest
from allauth.mfa.models import Authenticator
from allauth.usersessions.models import UserSession
from django.urls import reverse

from apps.accounts import admin, mfa_views
from apps.accounts.models import User
from apps.accounts.sessions import (
    end_other_sessions,
    end_sessions_after_password_change,
)
from apps.accounts.tests.admin import staff_with_totp
from apps.accounts.tests.factories import totp_code
from apps.accounts.tests.headless import (
    BROWSER,
    NEW_PASSWORD,
    PASSWORD,
    HeadlessSession,
)
from apps.accounts.tests.social_overlap import (
    OtherRequest,
    assert_admin_set_password_recorded,
    either_session_order,
    is_signed_in,
    other_session_id,
    remove_audit_rows,
    save_session_after,
    verified_player,
)
from apps.accounts.tests.test_fix_end_session_deadlock import EndsASession
from apps.audit.models import AuditAction, AuditEvent

pytestmark = pytest.mark.django_db(transaction=True)

TOTP_PATH = "account/authenticators/totp"


@pytest.fixture(autouse=True)
def _audit_rows_removed(transactional_db: None) -> Iterator[None]:
    yield
    remove_audit_rows()


@dataclass(frozen=True)
class Staff:
    """A superuser signed in on two devices, and the Account whose password
    they set from the first, ``acting``. The second may change their
    two-factor methods."""

    account: Any
    acting: HeadlessSession
    other_device: HeadlessSession
    target: User

    def set_password(self) -> int:
        url = reverse("admin:auth_user_password_change", args=[self.target.pk])
        sent = {
            "usable_password": "true",
            "password1": NEW_PASSWORD,
            "password2": NEW_PASSWORD,
        }
        headers = self.acting._headers()
        return int(self.acting.client.post(url, sent, headers=headers).status_code)

    def target_has(self, password: str) -> bool:
        return User.objects.get(pk=self.target.pk).check_password(password)


@pytest.fixture
def staff() -> Staff:
    account, secret = staff_with_totp(is_superuser=True)
    acting, other_device = HeadlessSession(BROWSER), HeadlessSession(BROWSER)
    codes = Authenticator.objects.get(
        user_id=account.pk, type=Authenticator.Type.RECOVERY_CODES
    )
    first, second = codes.wrap().get_unused_codes()[:2]
    assert acting.mfa_login(account.email, totp_code(secret)).status_code == 200
    assert other_device.mfa_login(account.email, first).status_code == 200
    assert other_device.mfa_reauthenticate(second).status_code == 200
    return Staff(account, acting, other_device, verified_player())


def _run_before_the_admin_commits(
    monkeypatch: pytest.MonkeyPatch, other: OtherRequest
) -> None:
    def end_sessions_then_let_the_other_wait(*args: Any) -> None:
        end_sessions_after_password_change(*args)
        other.run()

    monkeypatch.setattr(
        admin,
        "end_sessions_after_password_change",
        end_sessions_then_let_the_other_wait,
    )


def _ends_recorded() -> int:
    return AuditEvent.objects.filter(action=AuditAction.SESSION_END).count()


def _assert_only_the_other_device_is_left(staff: Staff) -> None:
    assert not is_signed_in(staff.acting)
    assert is_signed_in(staff.other_device)
    assert UserSession.objects.filter(user_id=staff.account.pk).count() == 1


def _end_acting(staff: Staff) -> Callable[[], int]:
    sent = {"sessions": [other_session_id(staff.other_device)]}
    return lambda: int(
        staff.other_device.delete_json("auth/sessions", sent).status_code
    )


@either_session_order
def test_a_method_removal_waits_for_a_set_password(
    monkeypatch: pytest.MonkeyPatch,
    staff: Staff,
    ended_first: bool,
    answers: tuple[int, ...],
) -> None:
    removal = OtherRequest(lambda: staff.other_device.delete(TOTP_PATH).status_code)
    _run_before_the_admin_commits(monkeypatch, removal)
    if ended_first:
        save_session_after(monkeypatch, removal)

    status = staff.set_password()

    assert removal.result() == 200
    assert removal.waited
    assert status in answers
    assert staff.target_has(NEW_PASSWORD)
    assert_admin_set_password_recorded(staff.target)
    assert not Authenticator.objects.filter(
        user_id=staff.account.pk, type=Authenticator.Type.TOTP
    ).exists()
    _assert_only_the_other_device_is_left(staff)


def test_a_set_password_that_waited_for_a_method_removal_is_refused(
    monkeypatch: pytest.MonkeyPatch, staff: Staff
) -> None:
    set_password = OtherRequest(staff.set_password)

    def let_the_admin_wait_then_end_sessions(*args: Any) -> None:
        set_password.run()
        end_other_sessions(*args)

    monkeypatch.setattr(
        mfa_views, "end_other_sessions", let_the_admin_wait_then_end_sessions
    )

    removed = staff.other_device.delete(TOTP_PATH)

    assert set_password.result() == 403
    assert set_password.waited
    assert removed.status_code == 200, removed.content
    assert staff.target_has(PASSWORD)
    _assert_only_the_other_device_is_left(staff)


@either_session_order
def test_a_session_ended_during_its_set_password_does_not_survive(
    monkeypatch: pytest.MonkeyPatch,
    staff: Staff,
    ended_first: bool,
    answers: tuple[int, ...],
) -> None:
    end = OtherRequest(_end_acting(staff))
    _run_before_the_admin_commits(monkeypatch, end)
    if ended_first:
        save_session_after(monkeypatch, end)

    status = staff.set_password()

    assert end.result() == 200
    assert end.waited
    assert status in answers
    assert staff.target_has(NEW_PASSWORD)
    assert_admin_set_password_recorded(staff.target)
    assert _ends_recorded() == 1
    _assert_only_the_other_device_is_left(staff)


def test_a_set_password_that_waited_for_its_session_to_end_is_refused(
    monkeypatch: pytest.MonkeyPatch, staff: Staff
) -> None:
    acting_id = other_session_id(staff.other_device)
    end = EndsASession(monkeypatch, staff.other_device, acting_id)
    end.meet()

    status = staff.set_password()

    assert end.status() == 200
    assert end.other_waited == [True]
    assert status == 403
    assert staff.target_has(PASSWORD)
    assert _ends_recorded() == 1
    _assert_only_the_other_device_is_left(staff)
