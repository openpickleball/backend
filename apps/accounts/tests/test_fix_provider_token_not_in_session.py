"""A provider's token never reaches the session (#176, decision 4, ADR
0151). allauth's OAuth 2 callback puts the token on the login, and
``SocialLogin.serialize()`` keeps it, so a pending signup and a connect
stashed for reauthentication would hold it in the session. Made-up data
only.
"""

import json
from typing import Any

import pytest
from allauth.account.models import EmailAddress
from allauth.socialaccount.models import SocialToken
from allauth.socialaccount.providers.dummy.provider import DummyProvider

from apps.accounts.tests.factories import UserFactory
from apps.accounts.tests.headless import BROWSER, PASSWORD, HeadlessSession
from apps.accounts.tests.social import (
    provider_answers,
    provider_login,
    redirect_to_provider,
)

pytestmark = pytest.mark.django_db

TOKEN = "made-up-provider-token-7q2x"
TOKEN_SECRET = "made-up-provider-token-secret-9w4z"


@pytest.fixture(autouse=True)
def _provider_sends_a_token(monkeypatch: pytest.MonkeyPatch) -> None:
    original = DummyProvider.sociallogin_from_response

    def with_token(self: Any, request: Any, response: Any) -> Any:
        login = original(self, request, response)
        login.token = SocialToken(token=TOKEN, token_secret=TOKEN_SECRET)
        return login

    monkeypatch.setattr(DummyProvider, "sociallogin_from_response", with_token)


def _session_text(session: HeadlessSession) -> str:
    return json.dumps(dict(session.client.session.items()), default=str)


def test_a_pending_signup_holds_no_token() -> None:
    session = HeadlessSession(BROWSER)

    provider_login(session, email="token.signup@example.org", verified=True)

    pending = session.client.session["socialaccount_sociallogin"]
    assert "token" not in pending
    text = _session_text(session)
    assert TOKEN not in text
    assert TOKEN_SECRET not in text


def test_a_connect_stashed_for_reauthentication_holds_no_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    email = "token.connect@example.org"
    account = UserFactory.create(email=email, password=PASSWORD)
    EmailAddress.objects.create(user=account, email=email, primary=True, verified=True)
    session = HeadlessSession(BROWSER)
    assert session.login(email).status_code == 200
    assert session.reauthenticate().status_code == 200
    started = redirect_to_provider(session, process="connect")
    # The reauthentication runs out at the provider, so allauth stashes
    # the login in the session to resume after a new one.
    monkeypatch.setattr(
        "allauth.account.internal.flows.reauthentication.did_recently_reauthenticate",
        lambda request: False,
    )

    provider_answers(session, started["Location"])

    text = _session_text(session)
    assert TOKEN not in text
    assert TOKEN_SECRET not in text
