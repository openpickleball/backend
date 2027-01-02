"""``sign_in_method_changed`` tells of each change to how an Account signs
in, inside the change's transaction (#976, ADR 0182). Made-up data only.
"""

from collections.abc import Iterator
from typing import Any

import pytest
from allauth.mfa.models import Authenticator
from allauth.socialaccount.models import SocialAccount
from django.contrib.auth import get_user_model
from django.contrib.sessions.backends.base import UpdateError
from django.db import connection
from django.urls import reverse

from apps.accounts.passkeys import remove_lost_method
from apps.accounts.sign_in_methods import SignInMethodChange, sign_in_method_changed
from apps.accounts.tests.admin import sign_in_to_admin, staff_with_totp
from apps.accounts.tests.factories import enroll_totp
from apps.accounts.tests.headless import (
    BROWSER,
    NEW_PASSWORD,
    PASSWORD,
    HeadlessSession,
)
from apps.accounts.tests.passkey_flows import (
    passkeys,
    stored_passkey,
    use_passkey_settings,
    verified_account,
)
from apps.accounts.tests.sign_in_changes import CHANGES, ready, reset_key

pytestmark = pytest.mark.django_db

C = SignInMethodChange
SET = {
    "usable_password": "true",
    "password1": NEW_PASSWORD,
    "password2": NEW_PASSWORD,
}
TURN_OFF = {"usable_password": "false", "unset-password": "1"}


class MadeUpRefusal(RuntimeError):
    pass


@pytest.fixture(autouse=True)
def _passkey_settings(settings: Any) -> None:
    use_passkey_settings(settings)


@pytest.fixture
def seen() -> Iterator[list[dict[str, Any]]]:
    """Every change reported, with whether its transaction was open."""
    changes: list[dict[str, Any]] = []

    def receive(sender: Any, signal: Any, **values: Any) -> None:
        # The test's own transaction is the outermost block, so the
        # change's is open only when there is a savepoint in it.
        changes.append({**values, "in_change": bool(connection.savepoint_ids)})

    sign_in_method_changed.connect(receive, dispatch_uid="methods-test")
    yield changes
    sign_in_method_changed.disconnect(dispatch_uid="methods-test")


def _event(
    account: Any, change: str, *, provider: str = "", by_staff: bool = False
) -> dict[str, Any]:
    return {
        "account_id": account.pk,
        "change": change,
        "provider": provider,
        "by_staff": by_staff,
        "in_change": True,
    }


@pytest.mark.parametrize(("name", "base"), CHANGES)
def test_each_change_is_reported_once_inside_its_transaction(
    name: str, base: str, seen: list[dict[str, Any]]
) -> None:
    change = ready(name, base)
    seen.clear()

    change.act()

    provider = "dummy" if name.startswith("provider") else ""
    assert seen == [_event(change.account, name, provider=provider)]


def _state(account: Any) -> tuple[Any, ...]:
    """The password, the methods, and the provider accounts stored now."""
    stored = get_user_model()._default_manager.get(pk=account.pk)
    return (
        stored.password,
        list(
            Authenticator.objects.filter(user_id=account.pk)
            .order_by("pk")
            .values_list("pk", "type")
        ),
        list(SocialAccount.objects.filter(user_id=account.pk).values_list("uid")),
    )


@pytest.mark.parametrize(("name", "base"), CHANGES)
def test_a_receiver_that_fails_undoes_the_change(name: str, base: str) -> None:
    change = ready(name, base)
    before = _state(change.account)

    def refuse(sender: Any, **kwargs: Any) -> None:
        raise MadeUpRefusal

    sign_in_method_changed.connect(refuse, dispatch_uid="refuse-test")
    try:
        # A session whose new key was rolled back too may fail to save after.
        with pytest.raises((MadeUpRefusal, UpdateError)):
            change.act()
    finally:
        sign_in_method_changed.disconnect(dispatch_uid="refuse-test")

    assert _state(change.account) == before


def test_a_reset_reports_each_method_it_removes(seen: list[dict[str, Any]]) -> None:
    account = verified_account()
    for _ in range(2):
        stored_passkey(account)
    SocialAccount.objects.create(user=account, provider="dummy", uid="5151")
    session = HeadlessSession(BROWSER)
    key = reset_key(session, account)

    session.post("auth/password/reset", {"key": key, "password": NEW_PASSWORD})

    assert seen == [
        _event(account, C.PROVIDER_DISCONNECTED, provider="dummy"),
        _event(account, C.PASSWORD_RESET),
        _event(account, C.PASSKEY_REMOVED),
        _event(account, C.PASSKEY_REMOVED),
    ]


def test_a_reset_of_a_staff_account_reports_no_passkey(
    seen: list[dict[str, Any]],
) -> None:
    account = verified_account(is_staff=True, mfa=False)
    stored_passkey(account)
    session = HeadlessSession(BROWSER)
    key = reset_key(session, account)

    session.post("auth/password/reset", {"key": key, "password": NEW_PASSWORD})

    assert len(passkeys(account)) == 1
    assert seen == [_event(account, C.PASSWORD_RESET)]


@pytest.mark.parametrize(
    ("data", "change"),
    [(SET, C.PASSWORD_CHANGED), (TURN_OFF, C.PASSWORD_TURNED_OFF)],
)
def test_a_password_staff_set_is_reported_as_theirs(
    data: dict[str, str], change: str, seen: list[dict[str, Any]]
) -> None:
    staff, secret = staff_with_totp(is_superuser=True)
    target = verified_account()
    session = sign_in_to_admin(staff, secret)

    response = session.client.post(
        reverse("admin:auth_user_password_change", args=[target.pk]),
        data,
        headers=session._headers(),
    )

    assert response.status_code == 302
    assert seen == [_event(target, change, by_staff=True)]


def test_a_refused_admin_form_reports_nothing(seen: list[dict[str, Any]]) -> None:
    staff, secret = staff_with_totp(is_superuser=True)
    session = sign_in_to_admin(staff, secret)

    response = session.client.post(
        reverse("admin:auth_user_password_change", args=[verified_account().pk]),
        {**SET, "password2": "different-B2"},
        headers=session._headers(),
    )

    assert response.status_code == 200
    assert seen == []


@pytest.mark.parametrize("page", ["own", "set"])
def test_a_staff_members_own_change_is_not_by_staff(
    page: str, seen: list[dict[str, Any]]
) -> None:
    staff, secret = staff_with_totp(is_superuser=True)
    session = sign_in_to_admin(staff, secret)
    own = {
        "old_password": PASSWORD,
        "new_password1": NEW_PASSWORD,
        "new_password2": NEW_PASSWORD,
    }
    url, data = {
        "own": (reverse("admin:password_change"), own),
        "set": (reverse("admin:auth_user_password_change", args=[staff.pk]), SET),
    }[page]

    response = session.client.post(url, data, headers=session._headers())

    assert response.status_code == 302
    assert seen == [_event(staff, C.PASSWORD_CHANGED)]


@pytest.mark.parametrize(
    ("kind", "change"),
    [("totp", C.TOTP_REMOVED), ("webauthn", C.PASSKEY_REMOVED)],
)
def test_a_lost_method_removed_at_the_console_is_by_staff(
    kind: str, change: str, seen: list[dict[str, Any]]
) -> None:
    account = verified_account(is_staff=True, mfa=False)
    if kind == "totp":
        enroll_totp(account)
    else:
        stored_passkey(account)

    remove_lost_method(account.pk, kind, "A made-up reason")

    assert seen == [_event(account, change, by_staff=True)]
