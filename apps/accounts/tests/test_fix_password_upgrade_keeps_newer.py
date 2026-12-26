"""Storing a password again with a newer hasher never replaces a password set
meanwhile (#859).

Checking a password whose hash is out of date stores it again. That write
had no condition, so an Account loaded before another request set a new
password wrote the older one back. The other request commits here just as the
check starts. Made-up data only.
"""

from collections.abc import Callable, Iterator
from typing import Any

import pytest
from allauth.usersessions.models import UserSession
from django.contrib.auth.hashers import identify_hasher, make_password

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
from apps.accounts.tests.social_overlap import (
    EMAIL,
    is_signed_in,
    remove_audit_rows,
    verified_player,
)
from apps.audit.models import AuditAction, AuditEvent

pytestmark = pytest.mark.django_db(transaction=True)

# The password another request sets meanwhile.
NEWER_PASSWORD = "a-third-made-up-Passw0rd-3"

each_client = pytest.mark.parametrize("base", [BROWSER, APP], ids=["browser", "app"])


@pytest.fixture(autouse=True)
def _audit_rows_removed(transactional_db: None) -> Iterator[None]:
    yield
    remove_audit_rows()


def _put_the_stored_hash_out_of_date(settings: Any) -> None:
    """Prefer another hasher than the one that made the stored hash."""
    first, *others = settings.PASSWORD_HASHERS
    settings.PASSWORD_HASHERS = [*others, first]


def _as_the_next_check_starts(
    monkeypatch: pytest.MonkeyPatch, act: Callable[[], object]
) -> None:
    """Run ``act`` once, when a request that has loaded its Account starts
    to check the password against it."""
    check_password = User.check_password
    acted: list[bool] = []

    def act_then_check(account: User, raw_password: str | None) -> bool:
        if not acted:
            acted.append(True)
            act()
        return check_password(account, raw_password)

    monkeypatch.setattr(User, "check_password", act_then_check)


def _signed_in(base: str) -> HeadlessSession:
    session = HeadlessSession(base)
    assert session.login(EMAIL).status_code == 200
    return session


def _change(session: HeadlessSession) -> Any:
    return session.post(
        "account/password/change",
        {"current_password": PASSWORD, "new_password": NEW_PASSWORD},
    )


def _stored() -> User:
    return User.objects.get(email=EMAIL)


def _recorded() -> list[Any]:
    events = AuditEvent.objects.filter(action=AuditAction.PASSWORD_CHANGE)
    return [event.after for event in events.order_by("pk")]


@each_client
def test_a_reset_during_the_check_keeps_its_password(
    monkeypatch: pytest.MonkeyPatch, settings: Any, base: str
) -> None:
    verified_player()
    acting = _signed_in(base)
    resetter = HeadlessSession(BROWSER)
    asked = resetter.post("auth/password/request", {"email": EMAIL})
    assert asked.status_code == 200
    key = key_from_link(link_in_last_mail(RESET_PREFIX), RESET_PREFIX)
    _put_the_stored_hash_out_of_date(settings)
    sent = {"key": key, "password": NEWER_PASSWORD}
    resets: list[int] = []
    _as_the_next_check_starts(
        monkeypatch,
        lambda: resets.append(resetter.post("auth/password/reset", sent).status_code),
    )

    answer = _change(acting)

    # A reset answers signed out.
    assert resets == [401]
    assert _stored().check_password(NEWER_PASSWORD)
    assert answer.status_code == 401, answer.content
    assert not is_signed_in(acting)
    assert _recorded() == [{"method": "reset"}]


@each_client
def test_a_password_set_during_the_check_refuses_a_session_with_no_row(
    monkeypatch: pytest.MonkeyPatch, settings: Any, base: str
) -> None:
    account = verified_player()
    acting = _signed_in(base)
    UserSession.objects.all().delete()
    _put_the_stored_hash_out_of_date(settings)
    newer = make_password(NEWER_PASSWORD)
    _as_the_next_check_starts(
        monkeypatch,
        lambda: User.objects.filter(pk=account.pk).update(password=newer),
    )

    answer = _change(acting)

    assert _stored().password == newer
    assert answer.status_code == 401, answer.content
    assert not is_signed_in(acting)
    assert _recorded() == []


def test_a_check_against_an_older_password_changes_nothing(settings: Any) -> None:
    loaded = verified_player()
    checked = loaded.password
    _put_the_stored_hash_out_of_date(settings)
    newer = make_password(NEWER_PASSWORD)
    User.objects.filter(pk=loaded.pk).update(password=newer)

    # The answer is about the password that was loaded.
    assert loaded.check_password(PASSWORD)

    assert _stored().password == newer
    assert loaded.password == checked


def test_a_check_with_nothing_meanwhile_stores_the_newer_hash(settings: Any) -> None:
    loaded = verified_player()
    old = identify_hasher(loaded.password).algorithm
    _put_the_stored_hash_out_of_date(settings)

    assert not loaded.check_password(NEW_PASSWORD)
    assert identify_hasher(_stored().password).algorithm == old
    assert loaded.check_password(PASSWORD)

    stored = _stored()
    assert identify_hasher(stored.password).algorithm != old
    assert loaded.password == stored.password
    assert stored.check_password(PASSWORD)
