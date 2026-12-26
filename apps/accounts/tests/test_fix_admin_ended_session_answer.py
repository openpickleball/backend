"""An admin password page answers 403 for a session that ended, also when the
request had just refreshed the session's last seen time (#859).

The refresh marks the session changed, so Django tried to save the ended
session after the page refused it, and answered 400. The session end runs
here in a real transaction of its own. Made-up data only.
"""

from collections.abc import Iterator
from typing import Any

import pytest
from django.conf import settings as django_settings
from django.urls import reverse

from apps.accounts.models import User
from apps.accounts.sessions import SESSION_SEEN_KEY
from apps.accounts.tests.factories import enroll_totp
from apps.accounts.tests.headless import (
    BROWSER,
    NEW_PASSWORD,
    PASSWORD,
    HeadlessSession,
)
from apps.accounts.tests.social_overlap import (
    EMAIL,
    is_signed_in,
    other_session_id,
    remove_audit_rows,
    verified_player,
)
from apps.accounts.tests.test_fix_end_session_deadlock import EndsASession

pytestmark = pytest.mark.django_db(transaction=True)

TARGET_EMAIL = "set.password.target@example.org"
OWN = {
    "old_password": PASSWORD,
    "new_password1": NEW_PASSWORD,
    "new_password2": NEW_PASSWORD,
}
SET = {
    "usable_password": "true",
    "password1": NEW_PASSWORD,
    "password2": NEW_PASSWORD,
}


@pytest.fixture(autouse=True)
def _audit_rows_removed(transactional_db: None) -> Iterator[None]:
    yield
    remove_audit_rows()


@pytest.mark.parametrize("page", ["own", "set"])
def test_a_refreshed_session_that_ended_gets_403(
    monkeypatch: pytest.MonkeyPatch, page: str
) -> None:
    account = verified_player(is_staff=True, is_superuser=True, mfa=False)
    target = verified_player(TARGET_EMAIL)
    codes = enroll_totp(account).recovery_codes
    acting, other_device = HeadlessSession(BROWSER), HeadlessSession(BROWSER)
    assert acting.mfa_login(EMAIL, codes[0]).status_code == 200
    assert other_device.mfa_login(EMAIL, codes[1]).status_code == 200
    acting_id = other_session_id(other_device)
    store = acting.store()
    store[SESSION_SEEN_KEY] -= django_settings.SESSION_SEEN_REFRESH_SECONDS
    store.save()
    url, sent = {
        "own": (reverse("admin:password_change"), OWN),
        "set": (reverse("admin:auth_user_password_change", args=[target.pk]), SET),
    }[page]
    end = EndsASession(monkeypatch, other_device, acting_id)
    end.meet()

    answer: Any = acting.client.post(url, sent, headers=acting._headers())

    assert end.status() == 200
    assert end.other_waited == [True]
    assert answer.status_code == 403
    assert django_settings.SESSION_COOKIE_NAME not in answer.cookies
    for email in (EMAIL, TARGET_EMAIL):
        assert User.objects.get(email=email).check_password(PASSWORD)
    assert not is_signed_in(acting)
    assert is_signed_in(other_device)
