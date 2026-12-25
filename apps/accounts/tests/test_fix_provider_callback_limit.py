"""Provider callbacks are limited per client IP (#177, ADR 0151).

Each callback with a state makes OPEN ask the provider for a token, on the
request's own worker. Without a limit, a signed-out client could loop the
redirect form and the callback, and make OPEN send as many token requests
as it liked. Made-up data only.
"""

from typing import Any

import pytest
from allauth.account.models import EmailAddress
from allauth.socialaccount.models import SocialAccount
from django.conf import settings as django_settings
from django.core.cache import cache

from apps.accounts.tests.factories import UserFactory
from apps.accounts.tests.google import (
    CALLBACK_PATH,
    CODE,
    GOOGLE_SUB,
    FakeGoogle,
    start,
    turn_google_on,
)
from apps.accounts.tests.headless import BROWSER, HeadlessSession

pytestmark = pytest.mark.django_db

EMAIL = "limited.player@example.org"
LIMIT = 30
IP = "198.51.100.7"
OTHER_IP = "198.51.100.8"


@pytest.fixture
def fake_google(settings: Any, monkeypatch: pytest.MonkeyPatch) -> FakeGoogle:
    return turn_google_on(settings, monkeypatch)


@pytest.fixture(autouse=True)
def _connected_player() -> None:
    account = UserFactory.create(email=EMAIL)
    EmailAddress.objects.create(user=account, email=EMAIL, primary=True, verified=True)
    SocialAccount.objects.create(user=account, provider="google", uid=GOOGLE_SUB)


def _callback(session: HeadlessSession, state: str, ip: str = IP) -> Any:
    return session.client.get(
        CALLBACK_PATH,
        {"state": state, "code": CODE},
        headers={"do-connecting-ip": ip},
    )


def _use_up_the_limit(google: FakeGoogle) -> None:
    """Send as many failing callbacks as one client IP may in a minute."""
    session = HeadlessSession(BROWSER)
    google.status = 400
    for _ in range(LIMIT):
        _callback(session, start(session)["state"])
    assert len(google.received) == LIMIT
    google.status = 200


def _signed_in(session: HeadlessSession) -> bool:
    return bool(session.get("auth/session").status_code == 200)


def test_a_callback_over_the_limit_asks_the_provider_nothing(
    fake_google: FakeGoogle,
) -> None:
    _use_up_the_limit(fake_google)
    session = HeadlessSession(BROWSER)

    response = _callback(session, start(session)["state"])

    assert len(fake_google.received) == LIMIT
    assert response.status_code == 302
    assert response["Location"] == (
        f"{django_settings.FRONTEND_URL}/account/provider/callback?error=rate_limited"
    )
    assert not _signed_in(session)


def test_another_client_ip_still_gets_through(fake_google: FakeGoogle) -> None:
    _use_up_the_limit(fake_google)
    session = HeadlessSession(BROWSER)
    state = start(session)["state"]
    _callback(session, state)
    assert not _signed_in(session)

    _callback(session, state, ip=OTHER_IP)

    assert _signed_in(session)


def test_a_limited_callbacks_state_works_once_the_limit_clears(
    fake_google: FakeGoogle,
) -> None:
    _use_up_the_limit(fake_google)
    session = HeadlessSession(BROWSER)
    state = start(session)["state"]
    _callback(session, state)
    assert not _signed_in(session)
    cache.clear()

    _callback(session, state)

    assert _signed_in(session)
