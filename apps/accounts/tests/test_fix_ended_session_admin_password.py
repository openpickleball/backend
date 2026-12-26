"""The admin's own password change is refused when its session ended while it
waited (#859).

Django's page saved the Account it had read before the wait, and gave the
ended session a new key. The other request runs here in a real transaction
of its own. Made-up data only.
"""

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

import pytest
from django.conf import settings as django_settings
from django.contrib.auth.hashers import make_password
from django.urls import reverse

from apps.accounts.models import User
from apps.accounts.tests.factories import enroll_totp
from apps.accounts.tests.headless import (
    BROWSER,
    NEW_PASSWORD,
    PASSWORD,
    HeadlessSession,
)
from apps.accounts.tests.social_overlap import (
    EMAIL,
    answer_after,
    is_signed_in,
    other_session_id,
    remove_audit_rows,
    verified_player,
)
from apps.accounts.tests.test_fix_end_session_deadlock import EndsASession
from apps.audit.models import AuditAction, AuditEvent

pytestmark = pytest.mark.django_db(transaction=True)

NEWER_PASSWORD = "a-third-made-up-Passw0rd-3"


@pytest.fixture(autouse=True)
def _audit_rows_removed(transactional_db: None) -> Iterator[None]:
    yield
    remove_audit_rows()


@dataclass(frozen=True)
class Staff:
    """A staff member signed in on two devices, who changes their own
    password in the admin from the first, ``acting``."""

    acting: HeadlessSession
    other_device: HeadlessSession

    def change_password(self) -> Any:
        sent = {
            "old_password": PASSWORD,
            "new_password1": NEW_PASSWORD,
            "new_password2": NEW_PASSWORD,
        }
        return self.acting.client.post(
            reverse("admin:password_change"), sent, headers=self.acting._headers()
        )


@pytest.fixture
def staff() -> Staff:
    account = verified_player(is_staff=True, mfa=False)
    codes = enroll_totp(account).recovery_codes
    acting, other_device = HeadlessSession(BROWSER), HeadlessSession(BROWSER)
    assert acting.mfa_login(EMAIL, codes[0]).status_code == 200
    assert other_device.mfa_login(EMAIL, codes[1]).status_code == 200
    return Staff(acting, other_device)


def _stored() -> User:
    return User.objects.get(email=EMAIL)


def _count(action: AuditAction) -> int:
    return AuditEvent.objects.filter(action=action).count()


def test_a_change_from_a_session_that_ended_is_refused(
    monkeypatch: pytest.MonkeyPatch, staff: Staff
) -> None:
    acting_id = other_session_id(staff.other_device)
    end = EndsASession(monkeypatch, staff.other_device, acting_id)
    end.meet()

    answer = staff.change_password()

    assert end.status() == 200
    assert end.other_waited == [True]
    assert answer.status_code == 403
    assert django_settings.SESSION_COOKIE_NAME not in answer.cookies
    assert _stored().check_password(PASSWORD)
    assert not is_signed_in(staff.acting)
    assert is_signed_in(staff.other_device)
    assert _count(AuditAction.SESSION_END) == 1
    assert _count(AuditAction.PASSWORD_CHANGE) == 0


@pytest.mark.parametrize(
    ("change", "status"),
    [
        ({"password": make_password(NEWER_PASSWORD)}, 403),
        ({"is_active": False}, 403),
        # As for any admin page: 404 for an Account that is not staff.
        ({"is_staff": False}, 404),
    ],
    ids=["password_changed", "deactivated", "demoted"],
)
def test_an_account_changed_meanwhile_keeps_the_change(
    staff: Staff, change: dict[str, Any], status: int
) -> None:
    answer = answer_after(
        staff.change_password,
        lambda: User.objects.filter(email=EMAIL).update(**change),
    )

    stored = _stored()
    assert {name: getattr(stored, name) for name in change} == change
    assert not stored.check_password(NEW_PASSWORD)
    assert answer.status_code == status
    assert _count(AuditAction.PASSWORD_CHANGE) == 0


def test_a_change_with_nothing_meanwhile_ends_the_other_sessions(
    staff: Staff,
) -> None:
    answer = staff.change_password()

    assert answer.status_code == 302
    assert _stored().check_password(NEW_PASSWORD)
    assert is_signed_in(staff.acting)
    assert not is_signed_in(staff.other_device)
    assert _count(AuditAction.PASSWORD_CHANGE) == 1
