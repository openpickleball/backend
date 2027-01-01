"""A password reset from a key disconnects every provider account, one
``social.disconnect`` event each, in the reset's transaction (#176,
decision 3, ADR 0151). Someone who knew the password could have
connected their own provider account, which signs in alone; the mailbox
owner's reset must lock them out. A signed-in password change keeps
them.

One provider account stays (#768): the Account had no usable password,
and the browser that resets is signed in to it through that provider
account. Every other reset disconnects them all, and whether or not one
stays, every session ends and every passkey goes. Made-up data only.
"""

import json
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import pytest
from allauth.account.internal.flows.login import record_authentication
from allauth.account.models import EmailAddress
from allauth.headless.constants import Client as HeadlessClient
from allauth.mfa.models import Authenticator
from allauth.socialaccount.models import SocialAccount
from allauth.usersessions.models import UserSession
from django.contrib.auth import HASH_SESSION_KEY
from django.contrib.auth.hashers import make_password
from django.db import transaction

from apps.accounts import session_views, social_adapter
from apps.accounts.social_adapter import provider_proven_by_session
from apps.accounts.tests.factories import UserFactory, enroll_totp, totp_code
from apps.accounts.tests.headless import (
    APP,
    BROWSER,
    NEW_PASSWORD,
    PASSWORD,
    RESET_PREFIX,
    SIGNUP_DETAILS,
    HeadlessSession,
    key_from_link,
    link_in_last_mail,
    pass_mfa,
    verify_from_last_mail,
)
from apps.accounts.tests.social import pending_flow, provider_login
from apps.audit.models import AuditAction, AuditEvent

pytestmark = pytest.mark.django_db

EMAIL = "resetting.player@example.org"
UIDS = ["5151", "6262"]
OTHER_EMAIL = "other.player@example.org"
OTHER_UID = "7373"


def _account(
    *, password: bool = True, email: str = EMAIL, uids: list[str] = UIDS
) -> Any:
    account = UserFactory.create(email=email, password=PASSWORD)
    if not password:
        account.set_unusable_password()
        account.save()
    EmailAddress.objects.create(user=account, email=email, primary=True, verified=True)
    for uid in uids:
        SocialAccount.objects.create(user=account, provider="dummy", uid=uid)
    return account


def _other_account() -> Any:
    return _account(password=False, email=OTHER_EMAIL, uids=[OTHER_UID])


def _reset_from(session: HeadlessSession) -> Any:
    """Ask for the reset link and use it, both from ``session``."""
    response = session.post("auth/password/request", {"email": EMAIL})
    assert response.status_code == 200
    key = key_from_link(link_in_last_mail(RESET_PREFIX), RESET_PREFIX)
    return session.post("auth/password/reset", {"key": key, "password": NEW_PASSWORD})


def _reset(base: str) -> Any:
    """A reset from a signed-out client."""
    return _reset_from(HeadlessSession(base))


def _signed_in(session: HeadlessSession) -> bool:
    return bool(session.get("auth/session").status_code == 200)


def _provider_session(uid: str) -> HeadlessSession:
    """A browser signed in through the provider account ``uid``."""
    session = HeadlessSession(BROWSER)
    provider_login(session, uid=int(uid))
    assert _signed_in(session)
    return session


def _connected(account: Any) -> list[str]:
    return list(
        SocialAccount.objects.filter(user=account)
        .order_by("pk")
        .values_list("uid", flat=True)
    )


def _disconnects() -> int:
    count: int = AuditEvent.objects.filter(action=AuditAction.SOCIAL_DISCONNECT).count()
    return count


@pytest.mark.parametrize("base", [BROWSER, APP], ids=["browser", "app"])
def test_a_reset_disconnects_every_provider_account(base: str) -> None:
    account = _account()

    response = _reset(base)

    assert response.status_code == 401
    assert not SocialAccount.objects.filter(user=account).exists()
    events = AuditEvent.objects.filter(action=AuditAction.SOCIAL_DISCONNECT)
    assert events.count() == len(UIDS)
    for event in events:
        assert event.actor_user_id == account.pk
        assert event.after == {"provider": "dummy"}
        assert not any(uid in json.dumps(event.after) for uid in UIDS)
    session = HeadlessSession(BROWSER)
    provider_login(session, uid=int(UIDS[0]))
    assert session.get("auth/session").status_code != 200


def test_a_passwordless_accounts_first_password_by_reset_disconnects_too() -> None:
    account = _account(password=False)

    _reset(BROWSER)

    account.refresh_from_db()
    assert account.has_usable_password()
    assert not SocialAccount.objects.filter(user=account).exists()


def test_a_signed_in_password_change_keeps_the_provider_accounts() -> None:
    account = _account()
    session = HeadlessSession(BROWSER)
    assert session.login(EMAIL).status_code == 200

    changed = session.post(
        "account/password/change",
        {"current_password": PASSWORD, "new_password": NEW_PASSWORD},
    )

    assert changed.status_code == 200, changed.json()
    assert SocialAccount.objects.filter(user=account).count() == len(UIDS)
    assert not AuditEvent.objects.filter(action=AuditAction.SOCIAL_DISCONNECT).exists()


@pytest.mark.parametrize("uid", UIDS)
def test_a_first_password_keeps_the_provider_account_signed_in_with(uid: str) -> None:
    account = _account(password=False)
    session = _provider_session(uid)
    elsewhere = _provider_session(uid)
    stores = [session.store(), elsewhere.store()]
    keys = [store.session_key or "" for store in stores]

    response = _reset_from(session)

    assert response.status_code == 401
    assert _connected(account) == [uid]
    assert _disconnects() == 1
    # Every session ended, this one included.
    assert not UserSession.objects.filter(user=account).exists()
    assert all(keys)
    assert not any(stores[0].exists(key) for key in keys)
    assert not _signed_in(session)
    assert not _signed_in(elsewhere)
    # Both ways of signing in work.
    _provider_session(uid)
    assert HeadlessSession(BROWSER).login(EMAIL, NEW_PASSWORD).status_code == 200


def test_a_kept_provider_account_does_not_keep_the_passkeys() -> None:
    account = _account(password=False)
    session = _provider_session(UIDS[0])
    Authenticator.objects.create(
        user=account,
        type=Authenticator.Type.WEBAUTHN,
        data={"name": "Phone", "credential": {}},
    )

    _reset_from(session)

    assert _connected(account) == [UIDS[0]]
    assert not Authenticator.objects.exists()


def test_a_provider_login_that_passed_the_second_factor_is_kept() -> None:
    account = _account(password=False)
    secret = enroll_totp(account).secret
    session = HeadlessSession(BROWSER)
    provider_login(session, uid=int(UIDS[0]))
    passed = session.post("auth/2fa/authenticate", {"code": totp_code(secret)})
    assert passed.status_code == 200, passed.json()

    _reset_from(session)

    assert _connected(account) == [UIDS[0]]


def test_a_provider_login_waiting_for_the_second_factor_keeps_nothing() -> None:
    account = _account(password=False)
    enroll_totp(account)
    session = HeadlessSession(BROWSER)
    provider_login(session, uid=int(UIDS[0]))
    assert not _signed_in(session)

    _reset_from(session)

    assert _connected(account) == []


def test_the_same_uid_at_another_provider_is_disconnected() -> None:
    account = _account(password=False, uids=UIDS[:1])
    SocialAccount.objects.create(user=account, provider="elsewhere", uid=UIDS[0])

    _reset_from(_provider_session(UIDS[0]))

    kept = SocialAccount.objects.get(user=account)
    assert (kept.provider, kept.uid) == ("dummy", UIDS[0])


def test_a_reset_from_another_accounts_session_keeps_nothing() -> None:
    account = _account(password=False)
    other = _other_account()
    session = _provider_session(OTHER_UID)

    _reset_from(session)

    assert _connected(account) == []
    assert _connected(other) == [OTHER_UID]
    assert _signed_in(session)


def _app_without_a_token() -> HeadlessSession:
    return HeadlessSession(APP)


def _app_with_the_browsers_session_key() -> HeadlessSession:
    session = HeadlessSession(APP)
    session.token = _provider_session(UIDS[0]).store().session_key
    assert _signed_in(session)
    return session


@pytest.mark.parametrize(
    "app_session", [_app_without_a_token, _app_with_the_browsers_session_key]
)
def test_the_app_client_keeps_nothing(
    app_session: Callable[[], HeadlessSession],
) -> None:
    account = _account(password=False)

    _reset_from(app_session())

    assert _connected(account) == []


def test_a_session_signed_in_without_a_provider_keeps_nothing() -> None:
    account = _account(password=False)
    session = HeadlessSession(BROWSER)
    session.client.force_login(account)
    pass_mfa(session.client.session, account)
    session.get("config")
    assert _signed_in(session)

    _reset_from(session)

    assert _connected(account) == []


def test_an_account_with_a_password_keeps_nothing() -> None:
    account = _account()

    _reset_from(_provider_session(UIDS[0]))

    assert _connected(account) == []


@pytest.mark.parametrize(
    ("last", "kept"),
    [
        ({"provider": "dummy", "uid": UIDS[1]}, [UIDS[1]]),
        ({"provider": "dummy", "uid": "not-connected"}, []),
        ({"provider": "dummy"}, []),
        ({"provider": "", "uid": UIDS[0]}, []),
        ({"provider": "dummy", "uid": int(UIDS[0])}, []),
    ],
)
def test_only_the_last_provider_login_in_the_session_counts(
    last: dict[str, Any], kept: list[str]
) -> None:
    account = _account(password=False)
    session = _provider_session(UIDS[0])
    store = session.store()
    record_authentication(
        SimpleNamespace(session=store), account, "socialaccount", **last
    )
    store.save()

    _reset_from(session)

    assert _connected(account) == kept


def test_a_provider_account_disconnected_before_the_reset_is_not_kept() -> None:
    account = _account(password=False)
    session = _provider_session(UIDS[0])
    SocialAccount.objects.filter(uid=UIDS[0]).delete()

    _reset_from(session)

    assert _connected(account) == []


def _before_the_lock(
    monkeypatch: pytest.MonkeyPatch, change: Callable[[], object]
) -> list[bool]:
    """Run ``change`` once, right before the reset locks the Account: what
    committed after the request loaded its Account and session. Returns a
    list that holds True once it ran."""
    lock_account = social_adapter.lock_account
    ran: list[bool] = []

    def changed_then_locked(pk: int) -> None:
        if not ran:
            ran.append(True)
            change()
        lock_account(pk)

    monkeypatch.setattr(session_views, "lock_account", changed_then_locked)
    return ran


def test_a_password_set_before_the_lock_refuses_the_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The key was for the Account as it was, so nothing is written."""
    account = _account(password=False)
    session = _provider_session(UIDS[0])
    accounts = type(account).objects.filter(pk=account.pk)
    ran = _before_the_lock(
        monkeypatch, lambda: accounts.update(password=make_password(PASSWORD))
    )

    response = _reset_from(session)

    assert ran
    assert response.status_code == 400
    assert response.json()["errors"][0]["code"] == "invalid_password_reset"
    assert accounts.get().check_password(PASSWORD)
    assert _connected(account) == UIDS
    assert _disconnects() == 0
    assert UserSession.objects.filter(user=account).exists()


def test_an_account_deactivated_before_the_lock_stays_deactivated(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """allauth saves the whole Account, so it must be given the row read
    under the lock, not the one the request loaded."""
    account = _account(password=False)
    accounts = type(account).objects.filter(pk=account.pk)
    ran = _before_the_lock(monkeypatch, lambda: accounts.update(is_active=False))

    _reset(BROWSER)

    assert ran
    assert not accounts.get().is_active
    assert _connected(account) == []


def test_a_session_ended_before_the_lock_keeps_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    account = _account(password=False)
    session = _provider_session(UIDS[0])
    store = session.store()
    ran = _before_the_lock(monkeypatch, store.delete)

    _reset_from(session)

    assert ran
    assert _connected(account) == []


def test_the_password_and_the_signed_in_account_are_each_checked() -> None:
    """The key check under the lock and the session's auth hash stop these
    over HTTP. Here neither does, so each check stands on its own: the
    password is read from the database, not from the objects the request
    loaded."""
    account = _account(password=False)
    store = _provider_session(UIDS[0]).store()

    def proven(user: Any) -> tuple[str, str] | None:
        request = SimpleNamespace(session=store, user=user)
        with transaction.atomic():
            return provider_proven_by_session(
                request, account, client=HeadlessClient.BROWSER
            )

    assert proven(account) == ("dummy", UIDS[0])
    assert proven(_other_account()) is None

    stored = type(account).objects.get(pk=account.pk)
    stored.set_password(PASSWORD)
    stored.save()
    store[HASH_SESSION_KEY] = stored.get_session_auth_hash()
    store.save()

    assert not account.has_usable_password()
    assert proven(account) is None


def test_a_reset_locks_out_someone_who_signed_up_with_the_owners_address() -> None:
    """Someone signs up with their own provider account and another
    person's address, and that person opens the verification link."""
    attacker = HeadlessSession(BROWSER)
    provider_login(attacker, uid=int(OTHER_UID), email=EMAIL, verified=False)
    signed_up = attacker.post(
        "auth/provider/signup", {"email": EMAIL, **SIGNUP_DETAILS}
    )
    assert signed_up.status_code == 401
    owner = HeadlessSession(BROWSER)
    verify_from_last_mail(owner.client, BROWSER, **owner._headers())
    account = SocialAccount.objects.get(uid=OTHER_UID).user
    assert EmailAddress.objects.get(user=account).verified
    # The provider login gets in now, so the reset has someone to lock out.
    attacker = _provider_session(OTHER_UID)
    assert not _signed_in(owner)

    _reset_from(owner)

    assert not _signed_in(attacker)
    assert _connected(account) == []
    again = HeadlessSession(BROWSER)
    provider_login(again, uid=int(OTHER_UID))
    assert not _signed_in(again)
    flow = pending_flow(again)
    assert flow is not None
    assert flow["id"] == "provider_signup"
    assert HeadlessSession(BROWSER).login(EMAIL, NEW_PASSWORD).status_code == 200


@pytest.mark.parametrize("base", [BROWSER, APP], ids=["browser", "app"])
def test_a_reset_of_a_sign_up_never_verified_records_the_disconnect(
    base: str,
) -> None:
    """allauth itself deletes the provider accounts of an Account that
    never signed in and has no verified address. The event must still be
    recorded."""
    signing_up = HeadlessSession(BROWSER)
    provider_login(signing_up, uid=int(OTHER_UID), email=EMAIL, verified=False)
    signed_up = signing_up.post(
        "auth/provider/signup", {"email": EMAIL, **SIGNUP_DETAILS}
    )
    assert signed_up.status_code == 401, signed_up.content
    account = SocialAccount.objects.get(uid=OTHER_UID).user
    assert account.last_login is None
    assert not EmailAddress.objects.filter(user=account, verified=True).exists()

    response = _reset(base)

    assert response.status_code == 401, response.content
    assert _connected(account) == []
    event = AuditEvent.objects.get(action=AuditAction.SOCIAL_DISCONNECT)
    assert event.actor_user_id == account.pk
    assert event.after == {"provider": "dummy"}
