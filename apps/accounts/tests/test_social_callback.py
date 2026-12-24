"""What a provider callback does around the provider's answer (#177, ADR
0151): the login's state is used once, a failure writes nothing, and
nothing read before the provider was asked is written back.
``test_social_callback_overlap.py`` has the requests that could deadlock
with it. Made-up data only.
"""

import threading
from collections.abc import Callable, Iterator
from functools import partial
from typing import Any

import pytest
from allauth.account.models import EmailAddress
from allauth.socialaccount.models import SocialAccount
from allauth.socialaccount.signals import social_account_added
from django.conf import settings as django_settings
from django.contrib.auth.signals import user_logged_in
from django.contrib.sessions.models import Session
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError
from django.http import HttpRequest, HttpResponseBase

from apps.accounts.models import User
from apps.accounts.tests.factories import enroll_totp
from apps.accounts.tests.google import (
    GOOGLE_SUB,
    FakeGoogle,
    come_back,
    start,
    turn_google_on,
)
from apps.accounts.tests.headless import BROWSER, NEW_PASSWORD, HeadlessSession
from apps.accounts.tests.social import error_of, pending_flow
from apps.accounts.tests.social_overlap import (
    EMAIL,
    OtherRequest,
    assert_overtaken,
    is_signed_in,
    remove_audit_rows,
    same_browser,
    signed_in,
    verified_player,
    while_google_answers,
)
from apps.audit.models import AuditAction, AuditEvent
from apps.partners.tests.admin_overlap import in_thread

pytestmark = pytest.mark.django_db(transaction=True)

# What the innermost middleware runs around each callback's view.
_before: list[Callable[[], object]] = []
_after: list[Callable[[], object]] = []


def around_the_callback(
    get_response: Callable[[HttpRequest], HttpResponseBase],
) -> Callable[[HttpRequest], HttpResponseBase]:
    """Runs ``_before`` once every middleware read the request's session,
    and ``_after`` before the session middleware can save it."""

    def middleware(request: HttpRequest) -> HttpResponseBase:
        if "/callback/" not in request.path:
            return get_response(request)
        for act in _before:
            act()
        response = get_response(request)
        for act in _after:
            act()
        return response

    return middleware


@pytest.fixture(autouse=True)
def _surroundings(settings: Any, transactional_db: None) -> Iterator[None]:
    settings.MIDDLEWARE = [
        *settings.MIDDLEWARE,
        f"{__name__}.{around_the_callback.__name__}",
    ]
    yield
    _before.clear()
    _after.clear()
    remove_audit_rows()


@pytest.fixture
def fake_google(settings: Any, monkeypatch: pytest.MonkeyPatch) -> FakeGoogle:
    return turn_google_on(settings, monkeypatch)


def _connected() -> User:
    account = verified_player()
    SocialAccount.objects.create(user=account, provider="google", uid=GOOGLE_SUB)
    return account


def _connects() -> int:
    return AuditEvent.objects.filter(action=AuditAction.SOCIAL_CONNECT).count()


def test_of_two_callbacks_with_one_state_one_asks_google(
    fake_google: FakeGoogle,
) -> None:
    _connected()
    browser = HeadlessSession(BROWSER)
    state = start(browser)["state"]
    tabs = [same_browser(browser), same_browser(browser)]
    # Both have read the session, state included, before either uses it.
    both_read = threading.Barrier(2)
    _before.append(lambda: both_read.wait(timeout=20))
    answers: list[Any] = []

    threads = [in_thread(partial(come_back, tab, state), answers) for tab in tabs]
    for thread in threads:
        thread.join(30)

    assert len(fake_google.received) == 1
    assert len(answers) == 2
    assert sorted(error_of(answer) or "" for answer in answers) == ["", "unknown"]
    (loser,) = [answer for answer in answers if error_of(answer)]
    # Neither set nor deleted: it may be the winner's by now.
    assert django_settings.SESSION_COOKIE_NAME not in loser.cookies
    assert sorted(is_signed_in(tab) for tab in tabs) == [False, True]


def test_a_callback_that_arrives_after_the_winner_leaves_the_cookie(
    fake_google: FakeGoogle,
) -> None:
    _connected()
    browser = HeadlessSession(BROWSER)
    state = start(browser)["state"]
    late = same_browser(browser)
    assert error_of(come_back(browser, state)) is None

    response = come_back(late, state)

    assert_overtaken(response)
    assert len(fake_google.received) == 1
    assert is_signed_in(browser)


def test_a_state_stays_used_after_a_connect(fake_google: FakeGoogle) -> None:
    account = verified_player()
    session = signed_in()
    state = start(session, process="connect")["state"]
    assert error_of(come_back(session, state)) is None

    assert error_of(come_back(session, state)) == "unknown"

    assert len(fake_google.received) == 1
    assert SocialAccount.objects.get().user_id == account.pk
    assert _connects() == 1
    assert is_signed_in(session)


def test_a_state_stays_used_after_google_refuses_the_code(
    fake_google: FakeGoogle,
) -> None:
    _connected()
    session = HeadlessSession(BROWSER)
    state = start(session)["state"]
    fake_google.status = 400
    assert error_of(come_back(session, state)) == "unknown"
    fake_google.status = 200

    assert error_of(come_back(session, state)) == "unknown"

    assert len(fake_google.received) == 1
    assert not is_signed_in(session)


def _failing_receiver(error: Exception) -> Callable[..., None]:
    def fail(**kwargs: Any) -> None:
        # allauth has written the provider account, and OPEN its event.
        assert SocialAccount.objects.exists()
        assert _connects() == 1
        raise error

    return fail


@pytest.mark.parametrize(
    "error", [PermissionDenied(), RuntimeError("made up"), IntegrityError("made up")]
)
def test_a_failure_after_the_writes_keeps_nothing(
    fake_google: FakeGoogle, error: Exception
) -> None:
    account = verified_player()
    session = signed_in()
    key = session.client.session.session_key
    state = start(session, process="connect")["state"]
    session.client.raise_request_exception = False
    fail = _failing_receiver(error)
    social_account_added.connect(fail)
    try:
        response = come_back(session, state)
    finally:
        social_account_added.disconnect(fail)

    if isinstance(error, PermissionDenied):
        assert error_of(response) == "permission_denied"
    else:
        assert response.status_code == 500
    assert django_settings.SESSION_COOKIE_NAME not in response.cookies
    assert not SocialAccount.objects.exists()
    assert _connects() == 0
    assert session.client.session.session_key == key
    assert is_signed_in(session)
    # The state is used all the same.
    assert error_of(come_back(session, state)) == "unknown"
    assert len(fake_google.received) == 1
    assert not SocialAccount.objects.filter(user=account).exists()


@pytest.mark.usefixtures("fake_google")
def test_a_login_that_fails_at_its_end_leaves_the_browser_signed_in_as_it_was() -> None:
    other = verified_player("connected.to.google@example.org")
    SocialAccount.objects.create(user=other, provider="google", uid=GOOGLE_SUB)
    last_login = other.last_login
    verified_player()
    session = signed_in()
    key = session.client.session.session_key
    state = start(session)["state"]
    replaced: list[bool] = []

    def fail(request: Any, **kwargs: Any) -> None:
        # allauth has already given the browser another session.
        replaced.append(request.session.session_key != key)
        raise PermissionDenied

    user_logged_in.connect(fail)
    try:
        response = come_back(session, state)
    finally:
        user_logged_in.disconnect(fail)

    assert replaced == [True]
    assert error_of(response) == "permission_denied"
    assert django_settings.SESSION_COOKIE_NAME not in response.cookies
    signed_in_as = session.get("auth/session").json()["data"]["user"]["email"]
    assert signed_in_as == EMAIL
    other.refresh_from_db()
    assert other.last_login == last_login


def test_a_session_ended_while_google_refuses_the_code_leaves_the_cookie(
    fake_google: FakeGoogle, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = HeadlessSession(BROWSER)
    state = start(session)["state"]
    fake_google.status = 400
    while_google_answers(
        monkeypatch, fake_google, lambda: Session.objects.all().delete()
    )

    assert_overtaken(come_back(session, state))


@pytest.mark.usefixtures("fake_google")
def test_a_refused_connect_leaves_the_other_accounts_provider_account() -> None:
    owner = verified_player("the.owner@example.org")
    held = SocialAccount.objects.create(user=owner, provider="google", uid=GOOGLE_SUB)
    verified_player()
    session = signed_in()

    response = come_back(session, start(session, process="connect")["state"])

    assert error_of(response) == "connected_other"
    stored = SocialAccount.objects.get()
    assert (stored.user_id, stored.last_login) == (owner.pk, held.last_login)
    assert is_signed_in(session)


def test_a_connect_writes_back_no_account_field_changed_meanwhile(
    fake_google: FakeGoogle, monkeypatch: pytest.MonkeyPatch
) -> None:
    account = verified_player()
    session = signed_in()
    state = start(session, process="connect")["state"]
    changed = "changed.meanwhile@example.org"

    def staff_change_the_account() -> int:
        EmailAddress.objects.filter(user=account).update(email=changed)
        return User.objects.filter(pk=account.pk).update(email=changed, is_staff=True)

    change = OtherRequest(staff_change_the_account)
    while_google_answers(monkeypatch, fake_google, change.run)

    response = come_back(session, state)

    assert change.result() == 1
    assert error_of(response) is None
    assert SocialAccount.objects.get().user_id == account.pk
    account.refresh_from_db()
    assert (account.email, account.is_staff) == (changed, True)


@pytest.mark.parametrize("change", ["password", "inactive"])
def test_a_connect_is_refused_when_the_account_no_longer_allows_it(
    fake_google: FakeGoogle, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    """The session row is still there: only the Account changed."""
    account = verified_player()
    session = signed_in()
    state = start(session, process="connect")["state"]

    def change_the_account() -> None:
        stored = User.objects.get(pk=account.pk)
        if change == "password":
            stored.set_password(NEW_PASSWORD)
        else:
            stored.is_active = False
        stored.save()

    other = OtherRequest(change_the_account)
    while_google_answers(monkeypatch, fake_google, other.run)

    response = come_back(session, state)

    assert other.result() is None
    assert error_of(response) == "permission_denied"
    assert not SocialAccount.objects.exists()
    account.refresh_from_db()
    assert account.check_password(NEW_PASSWORD) == (change == "password")
    assert account.is_active == (change == "password")


def test_logins_from_several_browsers_at_once_all_finish(
    fake_google: FakeGoogle, monkeypatch: pytest.MonkeyPatch
) -> None:
    _connected()
    browsers = [HeadlessSession(BROWSER) for _ in range(4)]
    # Two are signed in already, so their logins replace a session too.
    for browser in browsers[:2]:
        assert browser.login(User.objects.get().email).status_code == 200
    states = [start(browser)["state"] for browser in browsers]
    all_asked = threading.Barrier(len(browsers))
    while_google_answers(monkeypatch, fake_google, lambda: all_asked.wait(timeout=20))
    answers: list[Any] = []

    threads = [
        in_thread(partial(come_back, browser, state), answers)
        for browser, state in zip(browsers, states, strict=True)
    ]
    for thread in threads:
        thread.join(60)

    assert [error_of(answer) for answer in answers] == [None] * 4
    assert all(is_signed_in(browser) for browser in browsers)


@pytest.mark.usefixtures("fake_google")
def test_a_waiting_login_whose_session_ends_right_after_it_gets_no_400() -> None:
    enroll_totp(_connected())
    session = HeadlessSession(BROWSER)
    state = start(session)["state"]
    held: list[bool] = []

    def end_the_session() -> None:
        key = session.client.cookies[django_settings.SESSION_COOKIE_NAME].value
        held.append("account_login" in Session.objects.get(pk=key).get_decoded())
        Session.objects.filter(pk=key).delete()

    _after.append(end_the_session)

    response = come_back(session, state)

    # The callback's own transaction had saved the waiting login.
    assert held == [True]
    assert response.status_code == 302
    assert django_settings.SESSION_COOKIE_NAME not in response.cookies


@pytest.mark.usefixtures("fake_google")
def test_a_waiting_login_is_in_the_session() -> None:
    enroll_totp(_connected())
    session = HeadlessSession(BROWSER)

    response = come_back(session, start(session)["state"])

    assert error_of(response) is None
    flow = pending_flow(session)
    assert flow is not None
    assert flow["id"] == "mfa_authenticate"
