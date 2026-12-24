"""Helpers for the Sign in with Google tests (#177, ADR 0151).

``turn_google_on`` turns Google on with made-up credentials, through the
settings' own helper, and stands in for Google's token endpoint. Every
other URL allauth's HTTP session asks for is refused, so no test reaches
the network. Made-up data only.
"""

import json
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qsl, urlsplit

import jwt
import pytest
import requests

from apps.accounts.tests.headless import BROWSER, HeadlessSession
from apps.accounts.tests.social import redirect_to_provider
from config.settings import GOOGLE_PROVIDER_OPTIONS, _social_provider

CLIENT_ID = "made-up-client.apps.example.org"
CLIENT_SECRET = "made-up-google-secret"
GOOGLE_SUB = "100000000000000004242"
CODE = "made-up-authorization-code"
ACCESS_TOKEN = "made-up-access-token-3k8d"
TOKEN_URL = "https://oauth2.googleapis.com/token"
CALLBACK_PATH = "/_allauth/accounts/google/login/callback/"


def google_settings(client_id: str = CLIENT_ID) -> dict[str, dict[str, Any]]:
    """``SOCIALACCOUNT_PROVIDERS`` as the settings build it with Google on."""
    providers: dict[str, dict[str, Any]] = {"dummy": {}}
    _social_provider(
        providers,
        [],
        provider_id="google",
        app_path="allauth.socialaccount.providers.google",
        enabled=True,
        enabled_var="GOOGLE_LOGIN_ENABLED",
        client_id=client_id,
        client_id_var="GOOGLE_CLIENT_ID",
        secret=CLIENT_SECRET,
        secret_var="GOOGLE_SECRET",
        options=GOOGLE_PROVIDER_OPTIONS,
    )
    return providers


@dataclass
class FakeGoogle:
    """Google's token endpoint. ``claims`` go into the next id token,
    ``answer`` into the JSON next to it, and ``status`` is its status."""

    claims: dict[str, Any] = field(default_factory=dict)
    answer: dict[str, Any] = field(default_factory=dict)
    status: int = 200
    received: list[dict[str, Any]] = field(default_factory=list)

    def request(
        self, session: requests.Session, method: str, url: str, **kwargs: Any
    ) -> requests.Response:
        if (method, url) != ("POST", TOKEN_URL):
            raise AssertionError(f"A test asked for {method} {url}")
        self.received.append(kwargs["data"])
        body: dict[str, Any] = {"error": "invalid_grant"}
        if self.status == 200:
            body = {
                "access_token": ACCESS_TOKEN,
                "expires_in": 3599,
                "token_type": "Bearer",
                "id_token": self._id_token(),
                **self.answer,
            }
        response = requests.Response()
        response.status_code = self.status
        response.headers["content-type"] = "application/json; charset=utf-8"
        response._content = json.dumps(body).encode()
        return response

    def _id_token(self) -> str:
        now = int(time.time())
        claims = {
            "iss": "https://accounts.google.com",
            "aud": CLIENT_ID,
            "azp": CLIENT_ID,
            "sub": GOOGLE_SUB,
            "iat": now,
            "exp": now + 3600,
            **self.claims,
        }
        # allauth reads the claims without the signature, since it fetched
        # the token from Google itself.
        return jwt.encode(claims, "made-up-signing-key-" * 2, algorithm="HS256")


def turn_google_on(settings: Any, monkeypatch: pytest.MonkeyPatch) -> FakeGoogle:
    """Google turned on in ``settings``, with ``FakeGoogle`` answering."""
    settings.SOCIALACCOUNT_PROVIDERS = google_settings()
    google = FakeGoogle()

    def request(
        self: requests.Session, method: str, url: str, **kwargs: Any
    ) -> requests.Response:
        return google.request(self, method, url, **kwargs)

    monkeypatch.setattr(requests.Session, "request", request)
    return google


def query_of(url: str) -> dict[str, str]:
    """A URL's query, with each parameter there exactly once."""
    pairs = parse_qsl(urlsplit(url).query, keep_blank_values=True)
    assert len(pairs) == len(dict(pairs)), pairs
    return dict(pairs)


def start(session: HeadlessSession, *, process: str = "login") -> dict[str, str]:
    """POST the redirect form and return what the browser takes to Google."""
    response = redirect_to_provider(session, process=process, provider="google")
    assert response.status_code == 302, response
    location = str(response["Location"])
    assert location.startswith("https://accounts.google.com/"), location
    return query_of(location)


def come_back(session: HeadlessSession, state: str, **query: str) -> Any:
    """The browser's return from Google to OPEN's callback."""
    assert session.base == BROWSER
    return session.client.get(
        CALLBACK_PATH, {"state": state, **(query or {"code": CODE})}
    )


def google_login(
    session: HeadlessSession,
    google: FakeGoogle,
    *,
    process: str = "login",
    **claims: Any,
) -> Any:
    """A whole round trip. Returns the redirect back to the web app."""
    google.claims = claims
    return come_back(session, start(session, process=process)["state"])
