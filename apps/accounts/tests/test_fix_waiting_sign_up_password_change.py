"""A sign-up waiting for its email whose password changed meanwhile goes on
waiting, as one with a taken address does (#974).

allauth ends a waiting login when its Account's password changed. It also
makes a waiting login with no Account, for a sign-up with a taken address,
and that one goes on. The two must look alike, and the one whose password
changed must never sign anybody in. Made-up data only.
"""

from typing import Any

import pytest
from allauth.account.internal.stagekit import LOGIN_SESSION_KEY
from allauth.account.models import EmailAddress
from django.contrib.auth import get_user_model

from apps.accounts.sessions import check_lifetime
from apps.accounts.tests.factories import enroll_totp
from apps.accounts.tests.headless import (
    APP,
    BROWSER,
    NEW_PASSWORD,
    RESET_PREFIX,
    VERIFY_PREFIX,
    HeadlessSession,
    key_from_link,
    link_in_last_mail,
)
from apps.accounts.tests.passkey_flows import verified_account

pytestmark = pytest.mark.django_db

EMAIL = "waiting.sign.up@example.org"
NEW_KEY = "a-new-made-up-secret-key-for-this-test-only"


@pytest.fixture(params=[BROWSER, APP], ids=["browser", "app"])
def base(request: pytest.FixtureRequest) -> str:
    return str(request.param)


def _data(session: HeadlessSession) -> dict[str, Any]:
    """What ``auth/session`` answers a client that is not signed in."""
    response = session.get("auth/session")
    assert response.status_code == 401, response.content
    data: dict[str, Any] = response.json()["data"]
    return data


def _pending(session: HeadlessSession) -> list[str]:
    return [f["id"] for f in _data(session)["flows"] if f.get("is_pending")]


def _signed_up(base: str) -> tuple[HeadlessSession, str]:
    """A client whose sign-up waits, and the key from its email."""
    session = HeadlessSession(base)
    assert session.signup(EMAIL).status_code == 401
    assert session.store()[LOGIN_SESSION_KEY]["user_pk"] is not None
    return session, key_from_link(link_in_last_mail(VERIFY_PREFIX), VERIFY_PREFIX)


def _taken(base: str) -> HeadlessSession:
    """A client whose sign-up used the address of another Account."""
    session = HeadlessSession(base)
    assert session.signup(verified_account().email).status_code == 401
    assert session.store()[LOGIN_SESSION_KEY]["user_pk"] is None
    return session


def _reset_elsewhere() -> None:
    owner = HeadlessSession(BROWSER)
    assert owner.post("auth/password/request", {"email": EMAIL}).status_code == 200
    key = key_from_link(link_in_last_mail(RESET_PREFIX), RESET_PREFIX)
    done = owner.post("auth/password/reset", {"key": key, "password": NEW_PASSWORD})
    assert done.status_code == 401, done.content


def test_it_looks_the_same_as_a_sign_up_with_a_taken_address(base: str) -> None:
    session, _ = _signed_up(base)
    taken = _taken(base)
    _reset_elsewhere()

    # The second answer comes from the session the first one saved.
    for _ in range(2):
        assert _pending(session) == ["verify_email"]
        assert _data(session) == _data(taken)


def test_a_session_saved_for_another_reason_keeps_the_settled_login(
    base: str,
) -> None:
    session, _ = _signed_up(base)
    _reset_elsewhere()
    store = session.store()

    assert check_lifetime(store)
    assert not store.modified
    store["another"] = "made-up value"
    store.save()

    assert session.store()[LOGIN_SESSION_KEY]["user_pk"] is None
    assert _pending(session) == ["verify_email"]
    assert _data(session) == _data(_taken(base))


def test_a_sign_up_from_before_the_update_still_waits(base: str) -> None:
    session, _ = _signed_up(base)
    store = session.store()
    # As allauth stored it before 65.23, with no hash of the password.
    del store[LOGIN_SESSION_KEY]["user_auth_hash"]
    store.save()

    assert _pending(session) == ["verify_email"]


@pytest.mark.parametrize("changed", [False, True], ids=["unchanged", "changed"])
def test_only_an_unchanged_password_lets_the_wait_sign_in(
    base: str, changed: bool, settings: Any
) -> None:
    """OPEN keeps sign-in on verification off. Turned on, it shows whose
    wait can still sign in."""
    settings.ACCOUNT_LOGIN_ON_EMAIL_CONFIRMATION = True
    session, key = _signed_up(base)
    if changed:
        _reset_elsewhere()
        assert _pending(session) == ["verify_email"]

    session.post("auth/email/verify", {"key": key})

    assert EmailAddress.objects.get(email=EMAIL).verified
    signed_in = session.get("auth/session").status_code == 200
    assert signed_in is not changed


def test_a_rotated_secret_key_keeps_the_sign_up_tied_to_its_account(
    base: str, settings: Any
) -> None:
    settings.ACCOUNT_LOGIN_ON_EMAIL_CONFIRMATION = True
    session, key = _signed_up(base)
    held = session.store()[LOGIN_SESSION_KEY]
    settings.SECRET_KEY_FALLBACKS = [settings.SECRET_KEY]
    settings.SECRET_KEY = NEW_KEY

    assert _pending(session) == ["verify_email"]

    assert session.store()[LOGIN_SESSION_KEY]["user_pk"] == held["user_pk"]
    session.post("auth/email/verify", {"key": key})
    assert session.get("auth/session").status_code == 200


def test_the_hash_is_never_sent(base: str) -> None:
    session = HeadlessSession(base)
    answers = [session.signup(EMAIL), session.get("auth/session")]

    held = session.store()[LOGIN_SESSION_KEY]["user_auth_hash"]

    assert held
    assert not any(held in answer.content.decode() for answer in answers)


def test_a_login_waiting_for_a_code_still_ends(base: str) -> None:
    """Only a wait for the email is kept: allauth never makes one for a
    code with no Account."""
    account = verified_account()
    enroll_totp(account)
    session = HeadlessSession(base)
    session.login(account.email)
    assert _pending(session) == ["mfa_authenticate"]
    changed = get_user_model().objects.get(pk=account.pk)
    changed.set_password(NEW_PASSWORD)
    changed.save()

    assert _pending(session) == []
    assert LOGIN_SESSION_KEY not in session.store()
