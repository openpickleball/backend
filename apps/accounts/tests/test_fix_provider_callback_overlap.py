"""A provider callback that overlaps another from the same browser gets an
ordinary answer (#177, ADR 0151).

A player who reloads while OPEN asks the provider for a token sends the
callback twice. The first one's login replaces the session row, so the
second could not save the session it had already read: a 500. It must
also leave the browser's cookies alone, since the first answer may just
have set the new session cookie. ``test_social_callback_overlap.py`` has
the requests that arrive while the provider is asked. Made-up data only.
"""

from collections.abc import Callable, Iterator
from importlib import import_module
from typing import Any

import pytest
from allauth.account.models import EmailAddress
from allauth.socialaccount.internal import statekit
from allauth.socialaccount.models import SocialAccount
from django.conf import settings as django_settings
from django.contrib.auth import get_user_model
from django.http import HttpRequest, HttpResponseBase

from apps.accounts.tests.factories import UserFactory
from apps.accounts.tests.google import (
    GOOGLE_SUB,
    FakeGoogle,
    come_back,
    start,
    turn_google_on,
)
from apps.accounts.tests.headless import BROWSER, HeadlessSession

pytestmark = pytest.mark.django_db

EMAIL = "reloading.player@example.org"
ADDED_EMAIL = "written.meanwhile@example.org"

# What to run once, after every middleware read the request's session and
# before the view: what another request did in that moment.
_meanwhile: list[Callable[[], None]] = []


def another_request_meanwhile(
    get_response: Callable[[HttpRequest], HttpResponseBase],
) -> Callable[[HttpRequest], HttpResponseBase]:
    """The innermost middleware of these tests: runs ``_meanwhile``."""

    def middleware(request: HttpRequest) -> HttpResponseBase:
        while _meanwhile:
            _meanwhile.pop()()
        return get_response(request)

    return middleware


@pytest.fixture(autouse=True)
def _middleware(settings: Any) -> Iterator[None]:
    settings.MIDDLEWARE = [
        *settings.MIDDLEWARE,
        f"{__name__}.{another_request_meanwhile.__name__}",
    ]
    yield
    _meanwhile.clear()


@pytest.fixture
def fake_google(settings: Any, monkeypatch: pytest.MonkeyPatch) -> FakeGoogle:
    return turn_google_on(settings, monkeypatch)


@pytest.fixture(autouse=True)
def _connected_player() -> None:
    account = UserFactory.create(email=EMAIL)
    EmailAddress.objects.create(user=account, email=EMAIL, primary=True, verified=True)
    SocialAccount.objects.create(user=account, provider="google", uid=GOOGLE_SUB)


def _same_browser(session: HeadlessSession) -> HeadlessSession:
    """Another request's view of the same browser: its cookies as they are
    now."""
    other = HeadlessSession(BROWSER)
    for name, morsel in session.client.cookies.items():
        other.client.cookies[name] = morsel.value
    return other


def _delete_session(session: HeadlessSession) -> None:
    key = session.client.session.session_key
    import_module(django_settings.SESSION_ENGINE).SessionStore().delete(key)


def _signed_in(session: HeadlessSession) -> bool:
    return bool(session.get("auth/session").status_code == 200)


def _assert_quiet_refusal(response: Any) -> None:
    assert response.status_code == 302
    location, _, query = response["Location"].partition("?")
    assert location == f"{django_settings.FRONTEND_URL}/account/provider/callback"
    assert "error=unknown" in query.split("&")
    # Neither set nor deleted.
    assert django_settings.SESSION_COOKIE_NAME not in response.cookies


def test_a_callback_overtaken_by_the_same_sign_in_leaves_the_winner_signed_in(
    fake_google: FakeGoogle,
) -> None:
    session = HeadlessSession(BROWSER)
    state = start(session)["state"]
    winner = _same_browser(session)
    _meanwhile.append(lambda: come_back(winner, state))

    response = come_back(session, state)

    _assert_quiet_refusal(response)
    assert not _signed_in(session)
    assert _signed_in(winner)
    # Only the winner asked Google for a token.
    assert len(fake_google.received) == 1


def test_a_callback_whose_session_was_deleted_meanwhile_is_refused(
    fake_google: FakeGoogle,
) -> None:
    session = HeadlessSession(BROWSER)
    state = start(session)["state"]
    _meanwhile.append(lambda: _delete_session(session))

    response = come_back(session, state)

    _assert_quiet_refusal(response)
    assert not _signed_in(session)
    assert fake_google.received == []


@pytest.mark.usefixtures("fake_google")
def test_what_the_overtaken_callback_wrote_is_rolled_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = HeadlessSession(BROWSER)
    state = start(session)["state"]
    save_session = statekit._save_session
    wrote = []

    def write_then_save(request: HttpRequest) -> None:
        wrote.append(UserFactory.create(email=ADDED_EMAIL))
        _delete_session(session)
        save_session(request)

    monkeypatch.setattr(statekit, "_save_session", write_then_save)

    response = come_back(session, state)

    _assert_quiet_refusal(response)
    assert len(wrote) == 1
    assert not get_user_model().objects.filter(email=ADDED_EMAIL).exists()
