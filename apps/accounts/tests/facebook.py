"""Helpers for the Sign in with Facebook tests (#178, ADR 0151).

``turn_facebook_on`` turns Facebook on with made-up credentials, through
the settings' own helper, and stands in for the two Graph API calls: the
token exchange and the profile. Every other URL allauth's HTTP session
asks for is refused, so no test reaches the network. Made-up data only.
"""

import json
import re
from dataclasses import dataclass, field
from typing import Any

import pytest
import requests
from django.db import connection

from apps.accounts.tests.google import CODE, query_of
from apps.accounts.tests.headless import BROWSER, HeadlessSession
from apps.accounts.tests.social import redirect_to_provider
from config.settings import FACEBOOK_PROVIDER_OPTIONS, _social_provider

APP_ID = "100200300400500"
APP_SECRET = "made-up-facebook-secret"
FACEBOOK_ID = "9000000000004242"
ACCESS_TOKEN = "made-up-facebook-token-7r2w"
CALLBACK_PATH = "/_allauth/accounts/facebook/login/callback/"
# allauth reads VERSION once, when its Facebook app is first imported. The
# tests install the app with no settings, so they see allauth's default.
# test_social_facebook.py checks OPEN's version in a process of its own.
AUTHORIZE_URL = re.compile(r"https://www\.facebook\.com/v\d+\.0/dialog/oauth")
_GRAPH_URL = re.compile(r"https://graph\.facebook\.com/v\d+\.0/(.+)")
TOKEN = "oauth/access_token"
PROFILE = "me"


def facebook_settings() -> dict[str, dict[str, Any]]:
    """``SOCIALACCOUNT_PROVIDERS`` as the settings build it with Facebook on."""
    providers: dict[str, dict[str, Any]] = {"dummy": {}}
    _social_provider(
        providers,
        [],
        provider_id="facebook",
        app_path="allauth.socialaccount.providers.facebook",
        enabled=True,
        enabled_var="FACEBOOK_LOGIN_ENABLED",
        client_id=APP_ID,
        client_id_var="FACEBOOK_CLIENT_ID",
        secret=APP_SECRET,
        secret_var="FACEBOOK_SECRET",
        options=FACEBOOK_PROVIDER_OPTIONS,
    )
    return providers


@dataclass
class Asked:
    """One call to Facebook: which, its query, and whether OPEN had a
    transaction open."""

    call: str
    params: dict[str, Any]
    in_transaction: bool


@dataclass
class FakeFacebook:
    """Facebook's Graph API. ``profile`` is the ``/me`` answer next to the
    id, and ``refuses`` names the call that answers with an error."""

    profile: dict[str, Any] = field(default_factory=dict)
    refuses: str | None = None
    asked: list[Asked] = field(default_factory=list)

    def request(
        self, session: requests.Session, method: str, url: str, **kwargs: Any
    ) -> requests.Response:
        match = _GRAPH_URL.fullmatch(url)
        if method != "GET" or match is None or match[1] not in (TOKEN, PROFILE):
            raise AssertionError(f"A test asked for {method} {url}")
        assert not kwargs.get("data")
        call = match[1]
        self.asked.append(Asked(call, kwargs["params"], connection.in_atomic_block))
        status = 200
        body: dict[str, Any] = {"id": FACEBOOK_ID, **self.profile}
        if call == TOKEN:
            body = {
                "access_token": ACCESS_TOKEN,
                "token_type": "bearer",
                "expires_in": 5183944,
            }
        if call == self.refuses:
            status = 400
            body = {"error": {"message": "Made up", "type": "OAuthException"}}
        response = requests.Response()
        response.status_code = status
        response.url = url
        response.headers["content-type"] = "application/json; charset=UTF-8"
        response._content = json.dumps(body).encode()
        return response

    def params_of(self, call: str) -> dict[str, Any]:
        """The query of the one ``call`` made so far."""
        [params] = [asked.params for asked in self.asked if asked.call == call]
        return params


def turn_facebook_on(settings: Any, monkeypatch: pytest.MonkeyPatch) -> FakeFacebook:
    """Facebook turned on in ``settings``, with ``FakeFacebook`` answering."""
    settings.SOCIALACCOUNT_PROVIDERS = facebook_settings()
    facebook = FakeFacebook()

    def request(
        self: requests.Session, method: str, url: str, **kwargs: Any
    ) -> requests.Response:
        return facebook.request(self, method, url, **kwargs)

    monkeypatch.setattr(requests.Session, "request", request)
    return facebook


def start(session: HeadlessSession, *, process: str = "login") -> dict[str, str]:
    """POST the redirect form and return what the browser takes to Facebook."""
    response = redirect_to_provider(session, process=process, provider="facebook")
    assert response.status_code == 302, response
    location = str(response["Location"])
    assert AUTHORIZE_URL.fullmatch(location.partition("?")[0]), location
    return query_of(location)


def come_back(session: HeadlessSession, state: str, **query: str) -> Any:
    """The browser's return from Facebook to OPEN's callback."""
    assert session.base == BROWSER
    return session.client.get(
        CALLBACK_PATH, {"state": state, **(query or {"code": CODE})}
    )


def facebook_login(
    session: HeadlessSession,
    facebook: FakeFacebook,
    *,
    process: str = "login",
    **profile: Any,
) -> Any:
    """A whole round trip. Returns the redirect back to the web app."""
    facebook.profile = profile
    return come_back(session, start(session, process=process)["state"])
