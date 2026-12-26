"""A password change whose session ended while it waited is refused (#859).

The request that holds the Account may end the session, set another
password, or change the Account while a password change waits for it. The
change went on with what it had read before: the ended session lived on
under a new key, and the save wrote every field of the older Account back.
The other request runs here in a real transaction of its own. Made-up data
only.
"""

from collections.abc import Callable, Iterator
from typing import Any

import pytest
from allauth.usersessions.models import UserSession
from django.conf import settings as django_settings
from django.contrib.auth.hashers import identify_hasher, make_password

from apps.accounts import session_views
from apps.accounts.models import User
from apps.accounts.tests.headless import (
    APP,
    BROWSER,
    NEW_PASSWORD,
    PASSWORD,
    RESET_PREFIX,
    HeadlessSession,
    key_from_link,
    link_in_last_mail,
)
from apps.accounts.tests.passkey_flows import (
    LOGIN_PATH,
    REAUTHENTICATE_PATH,
    send_passkey,
    stored_passkey,
    use_passkey_settings,
)
from apps.accounts.tests.social_overlap import (
    EMAIL,
    OtherRequest,
    answer_after,
    is_signed_in,
    other_session_id,
    remove_audit_rows,
    same_browser,
    verified_player,
)
from apps.accounts.tests.test_fix_end_session_deadlock import EndsASession
from apps.accounts.tests.webauthn import SoftwarePasskey
from apps.audit.models import AuditAction, AuditEvent

pytestmark = pytest.mark.django_db(transaction=True)

CHANGE_PATH = "account/password/change"
# The password another request sets while the change waits.
NEWER_PASSWORD = "a-third-made-up-Passw0rd-3"

each_client = pytest.mark.parametrize("base", [BROWSER, APP], ids=["browser", "app"])


@pytest.fixture(autouse=True)
def _audit_rows_removed(transactional_db: None) -> Iterator[None]:
    yield
    remove_audit_rows()


@pytest.fixture(autouse=True)
def _passkey_settings(settings: Any) -> None:
    use_passkey_settings(settings)


def _signed_in(base: str) -> HeadlessSession:
    session = HeadlessSession(base)
    assert session.login(EMAIL).status_code == 200
    return session


def _passwordless_player() -> tuple[User, SoftwarePasskey]:
    account = verified_player()
    account.set_unusable_password()
    account.save()
    return account, stored_passkey(account)


def _signed_in_with(base: str, passkey: SoftwarePasskey) -> HeadlessSession:
    """A session that may set a first password."""
    session = HeadlessSession(base)
    for path in (LOGIN_PATH, REAUTHENTICATE_PATH):
        assert send_passkey(session, path, passkey).status_code == 200
    return session


def _change(session: HeadlessSession, password: str = NEW_PASSWORD) -> Any:
    return session.post(
        CHANGE_PATH, {"current_password": PASSWORD, "new_password": password}
    )


def _set(session: HeadlessSession, password: str = NEW_PASSWORD) -> Any:
    return session.post(CHANGE_PATH, {"new_password": password})


def _stored() -> User:
    return User.objects.get(email=EMAIL)


def _events(action: AuditAction) -> list[Any]:
    events = AuditEvent.objects.filter(action=action).order_by("pk")
    return [event.after for event in events]


def _assert_refused(answer: Any) -> None:
    """Signed out, with the browser's cookie neither set nor deleted."""
    assert answer.status_code == 401, answer.content
    assert answer.json()["meta"]["is_authenticated"] is False
    assert django_settings.SESSION_COOKIE_NAME not in answer.cookies


def _run_while_it_ends_sessions(
    monkeypatch: pytest.MonkeyPatch, name: str, waiting: OtherRequest
) -> None:
    """Start ``waiting`` when the next request reaches ``name``, where it
    holds the Account and has not committed."""
    ends_sessions = getattr(session_views, name)
    started: list[bool] = []

    def start_then_end_sessions(*args: Any) -> None:
        if not started:
            started.append(True)
            waiting.run()
        ends_sessions(*args)

    monkeypatch.setattr(session_views, name, start_then_end_sessions)


@each_client
def test_a_change_from_a_session_that_ended_is_refused(
    monkeypatch: pytest.MonkeyPatch, base: str
) -> None:
    verified_player()
    acting = _signed_in(base)
    other_device = _signed_in(BROWSER)
    acting_id = other_session_id(other_device)
    third = _signed_in(APP)
    end = EndsASession(monkeypatch, other_device, acting_id)
    end.meet()

    answer = _change(acting)

    assert end.status() == 200
    assert end.other_waited == [True]
    _assert_refused(answer)
    assert _stored().check_password(PASSWORD)
    assert not is_signed_in(acting)
    assert is_signed_in(other_device)
    assert is_signed_in(third)
    assert UserSession.objects.count() == 2
    assert len(_events(AuditAction.SESSION_END)) == 1
    assert _events(AuditAction.PASSWORD_CHANGE) == []


@each_client
def test_a_first_password_from_a_session_that_ended_is_refused(
    monkeypatch: pytest.MonkeyPatch, base: str
) -> None:
    _account, passkey = _passwordless_player()
    acting = _signed_in_with(base, passkey)
    other_device = _signed_in_with(BROWSER, passkey)
    acting_id = other_session_id(other_device)
    third = _signed_in_with(APP, passkey)
    end = EndsASession(monkeypatch, other_device, acting_id)
    end.meet()

    answer = _set(acting)

    assert end.status() == 200
    assert end.other_waited == [True]
    _assert_refused(answer)
    assert not _stored().has_usable_password()
    assert not is_signed_in(acting)
    assert is_signed_in(other_device)
    assert is_signed_in(third)
    assert len(_events(AuditAction.SESSION_END)) == 1
    assert _events(AuditAction.PASSWORD_CHANGE) == []


@each_client
def test_a_reset_that_commits_first_keeps_its_password(
    monkeypatch: pytest.MonkeyPatch, base: str
) -> None:
    verified_player()
    acting = _signed_in(base)
    resetter = HeadlessSession(BROWSER)
    asked = resetter.post("auth/password/request", {"email": EMAIL})
    assert asked.status_code == 200
    key = key_from_link(link_in_last_mail(RESET_PREFIX), RESET_PREFIX)
    change = OtherRequest(lambda: _change(acting))
    _run_while_it_ends_sessions(monkeypatch, "end_all_sessions", change)

    reset = resetter.post(
        "auth/password/reset", {"key": key, "password": NEWER_PASSWORD}
    )

    # A reset answers signed out.
    assert reset.status_code == 401, reset.content
    answer = change.result()
    assert change.waited
    _assert_refused(answer)
    assert _stored().check_password(NEWER_PASSWORD)
    assert not is_signed_in(acting)
    assert _events(AuditAction.PASSWORD_CHANGE) == [{"method": "reset"}]


@each_client
def test_a_first_password_another_device_set_first_stays(
    monkeypatch: pytest.MonkeyPatch, base: str
) -> None:
    _account, passkey = _passwordless_player()
    acting = _signed_in_with(base, passkey)
    other_device = _signed_in_with(BROWSER, passkey)
    waiting = OtherRequest(lambda: _set(acting))
    _run_while_it_ends_sessions(monkeypatch, "end_other_sessions", waiting)

    first = _set(other_device, NEWER_PASSWORD)

    assert first.status_code == 200, first.content
    answer = waiting.result()
    assert waiting.waited
    _assert_refused(answer)
    assert _stored().check_password(NEWER_PASSWORD)
    assert not is_signed_in(acting)
    assert is_signed_in(other_device)
    assert _events(AuditAction.PASSWORD_CHANGE) == [{"method": "set"}]


def test_a_second_change_in_the_same_browser_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    verified_player()
    browser = _signed_in(BROWSER)
    other_tab = same_browser(browser)
    second = OtherRequest(lambda: _change(other_tab))
    _run_while_it_ends_sessions(monkeypatch, "end_other_sessions", second)

    first = _change(browser, NEWER_PASSWORD)

    assert first.status_code == 200, first.content
    answer = second.result()
    assert second.waited
    _assert_refused(answer)
    assert _stored().check_password(NEWER_PASSWORD)
    assert is_signed_in(browser)
    assert _events(AuditAction.PASSWORD_CHANGE) == [{"method": "change"}]


@each_client
def test_a_password_changed_meanwhile_refuses_a_session_with_no_row(
    base: str,
) -> None:
    account = verified_player()
    acting = _signed_in(base)
    # A session made before user sessions were installed: nothing ends it
    # but the password.
    UserSession.objects.all().delete()
    newer = make_password(NEWER_PASSWORD)

    answer = answer_after(
        lambda: _change(acting),
        lambda: User.objects.filter(pk=account.pk).update(password=newer),
    )

    _assert_refused(answer)
    assert _stored().check_password(NEWER_PASSWORD)
    assert not is_signed_in(acting)
    assert _events(AuditAction.PASSWORD_CHANGE) == []


@each_client
def test_an_account_deactivated_meanwhile_stays_deactivated(base: str) -> None:
    account = verified_player()
    acting = _signed_in(base)

    answer = answer_after(
        lambda: _change(acting),
        lambda: User.objects.filter(pk=account.pk).update(is_active=False),
    )

    _assert_refused(answer)
    assert not _stored().is_active
    assert _stored().check_password(PASSWORD)
    assert _events(AuditAction.PASSWORD_CHANGE) == []


@each_client
def test_a_staff_flag_removed_meanwhile_stays_removed(base: str) -> None:
    account = verified_player(is_staff=True, mfa=False)
    acting = _signed_in(base)

    answer = answer_after(
        lambda: _change(acting),
        lambda: User.objects.filter(pk=account.pk).update(is_staff=False),
    )

    # The session still holds, so the change itself goes through.
    assert answer.status_code == 200, answer.content
    assert not _stored().is_staff
    assert _stored().check_password(NEW_PASSWORD)
    assert is_signed_in(acting)


@each_client
def test_a_change_that_also_upgrades_the_old_hash_succeeds(
    settings: Any, base: str
) -> None:
    """Checking the current password may store it again with the newer
    hasher, which changes the hash the session holds. Nobody else changed
    anything, so the change goes through."""
    verified_player()
    acting = _signed_in(base)
    old = identify_hasher(_stored().password).algorithm
    settings.PASSWORD_HASHERS = [
        name for name in settings.PASSWORD_HASHERS if "MD5" not in name
    ] + ["django.contrib.auth.hashers.MD5PasswordHasher"]

    answer = _change(acting)

    assert answer.status_code == 200, answer.content
    assert identify_hasher(_stored().password).algorithm != old
    assert _stored().check_password(NEW_PASSWORD)
    assert is_signed_in(acting)
    assert _events(AuditAction.PASSWORD_CHANGE) == [{"method": "change"}]


def _end_acting(other_device: HeadlessSession) -> Callable[[], Any]:
    sent = {"sessions": [other_session_id(other_device)]}
    return lambda: other_device.delete_json("auth/sessions", sent)


@each_client
def test_a_session_end_that_waited_for_the_change_ends_nothing(
    monkeypatch: pytest.MonkeyPatch, base: str
) -> None:
    """The reverse order: the change holds the Account first, and ends the
    other device's session."""
    verified_player()
    acting = _signed_in(base)
    other_device = _signed_in(BROWSER)
    end = OtherRequest(_end_acting(other_device))
    _run_while_it_ends_sessions(monkeypatch, "end_other_sessions", end)

    changed = _change(acting)

    assert changed.status_code == 200, changed.content
    answer = end.result()
    assert end.waited
    _assert_refused(answer)
    assert _stored().check_password(NEW_PASSWORD)
    assert is_signed_in(acting)
    assert not is_signed_in(other_device)
    assert _events(AuditAction.SESSION_END) == []
    assert _events(AuditAction.PASSWORD_CHANGE) == [{"method": "change"}]
