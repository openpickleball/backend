"""A password the player changed is never reported as one staff set (#976).

The admin's set-password page waits for the Account's lock. When the player
changed the password meanwhile, and Django then saved nothing for the staff
member (it answers 302 for conflicting form data), the page took the
player's change for its own: it told the player that staff set a password,
and ended every session. Made-up data only.
"""

from typing import Any

import pytest
from allauth.usersessions.models import UserSession
from django.contrib.auth import get_user_model
from django.contrib.auth.hashers import make_password
from django.core import mail
from django.urls import reverse

from apps.accounts import admin as accounts_admin
from apps.accounts.social_adapter import lock_accounts
from apps.accounts.tests.admin import (
    sign_in_to_admin,
    staff_with_totp,
    verified_account,
)
from apps.accounts.tests.headless import APP, NEW_PASSWORD, HeadlessSession

pytestmark = pytest.mark.django_db

CONFLICTING = {"usable_password": "false", "password1": "", "password2": ""}
SET = {
    "usable_password": "true",
    "password1": "staff-made-up-Passw0rd-3",
    "password2": "staff-made-up-Passw0rd-3",
}


@pytest.mark.parametrize(("data", "changes"), [(CONFLICTING, False), (SET, True)])
def test_only_a_password_staff_really_set_is_theirs(
    data: dict[str, str], changes: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    staff, secret = staff_with_totp(is_superuser=True)
    acting = sign_in_to_admin(staff, secret)
    target = verified_account()
    player = HeadlessSession(APP)
    assert player.login(target.email).status_code == 200
    mail.outbox.clear()

    def lock_after_the_player(pks: Any) -> None:
        """The player's change commits while the page waits for the lock."""
        get_user_model()._default_manager.filter(pk=target.pk).update(
            password=make_password(NEW_PASSWORD)
        )
        lock_accounts(pks)

    monkeypatch.setattr(accounts_admin, "lock_accounts", lock_after_the_player)

    response = acting.client.post(
        reverse("admin:auth_user_password_change", args=[target.pk]),
        data,
        headers=acting._headers(),
    )

    assert response.status_code == 302
    target.refresh_from_db()
    assert target.check_password(NEW_PASSWORD) is not changes
    assert [message.to for message in mail.outbox] == ([[target.email]] * changes)
    assert UserSession.objects.filter(user_id=target.pk).exists() is not changes
