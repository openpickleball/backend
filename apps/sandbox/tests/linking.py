"""Helpers for the sandbox's Log in with OPEN tests (#597).

The real headless login, authorize step, consent API, and token
endpoint, with the published sandbox values. Made-up data only.
"""

import base64
import hashlib
import secrets
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

from django.conf import settings
from django.test import Client, override_settings

from apps.accounts.tests.headless import BROWSER, browser_client, csrf_header, login
from apps.sandbox import seed

SANDBOX = {"OPEN_SANDBOX": True, "DEBUG": True}
LINKING_SCOPES = ["eligibility:read", "profile:read", "ratings:read"]
STATE = "made-up-sandbox-state"


def pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def query(url: str) -> dict[str, list[str]]:
    return parse_qs(urlsplit(url).query, keep_blank_values=True)


def base(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}{parts.path}"


def sign_in(email: str, password: str | None = None) -> Any:
    """A browser client and its answer to the headless password login,
    with the published player password unless ``password`` is given."""
    client = browser_client()
    if password is None:
        password = seed.SANDBOX_PLAYER_PASSWORD
    response = login(client, BROWSER, email, password, **csrf_header(client))
    return client, response


def authorize(client: Client, challenge: str) -> Any:
    query = urlencode(
        {
            "response_type": "code",
            "client_id": seed.SANDBOX_CLIENT_ID,
            "redirect_uri": seed.SANDBOX_REDIRECT_URI,
            "scope": " ".join(LINKING_SCOPES),
            "state": STATE,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
    )
    return client.get(f"/oauth/authorize/?{query}")


def consent(client: Client, action: str, authorized: Any) -> Any:
    assert authorized.status_code == 302, authorized.content
    location = authorized["Location"]
    assert base(location) == settings.OAUTH_CONSENT_URL
    handle = query(location)["request"][0]
    return client.post(
        f"/api/v1/me/link-requests/{handle}/{action}",
        content_type="application/json",
        headers=csrf_header(client),
    )


def exchange(code: str, verifier: str) -> Any:
    pair = f"{seed.SANDBOX_CLIENT_ID}:{seed.SANDBOX_CLIENT_SECRET}".encode()
    return Client().post(
        "/oauth/token/",
        {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": seed.SANDBOX_REDIRECT_URI,
            "code_verifier": verifier,
        },
        headers={"Authorization": f"Basic {base64.b64encode(pair).decode()}"},
    )


def player_token(platform_player_id: str) -> str:
    """A seeded player's access token, through the whole flow in sandbox
    settings: sign in, authorize, allow, and exchange the code."""
    with override_settings(**SANDBOX):
        client, response = sign_in(f"{platform_player_id}@sandbox.invalid")
        assert response.status_code == 200, response.content
        verifier, challenge = pkce()
        approved = consent(client, "approve", authorize(client, challenge))
        assert approved.status_code == 200, approved.content
        code = query(approved.json()["redirect_to"])["code"][0]
        issued = exchange(code, verifier)
    assert issued.status_code == 200, issued.content
    token: str = issued.json()["access_token"]
    return token
