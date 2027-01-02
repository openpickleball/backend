"""Helpers for the Log in with OPEN browser flow tests (issue #75).

The authorize URL, a PKCE pair, signed-in browser clients, the consent
API paths, and a player's token pair through the whole flow. Made-up data
only.
"""

import base64
import hashlib
import secrets
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs, urlencode, urlsplit

from allauth.account.authentication import AUTHENTICATION_METHODS_SESSION_KEY
from django.conf import settings
from django.test import Client

from apps.accounts.tests.headless import browser_client, csrf_header, pass_mfa
from apps.partners.models import PartnerApplication
from apps.partners.scopes import ASSISTANT_RESOURCE
from apps.partners.tests.factories import LINKING_REDIRECT_URI, LINKING_SECRET

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

AUTHORIZE_URL = "/oauth/authorize/"
LINK_REQUESTS = "/api/v1/me/link-requests"
TOKEN_URL = "/oauth/token/"
# The issuer django-oauth-toolkit derives for the test server (RFC 9207).
ISSUER = "http://testserver"
STATE = "made-up-state-value"


def pkce() -> tuple[str, str]:
    """A made-up PKCE verifier and its S256 challenge."""
    verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def authorize_url(
    application: PartnerApplication, challenge: str | None = None, **params: Any
) -> str:
    """The authorize URL for ``application``, with the ``resource`` an AI
    assistant must name (#943). A parameter set to None is left out, and a
    list repeats it."""
    values: dict[str, Any] = {
        "response_type": "code",
        "client_id": application.client_id,
        "redirect_uri": LINKING_REDIRECT_URI,
        "scope": "profile:read ratings:read",
        "state": STATE,
        "code_challenge": challenge if challenge is not None else pkce()[1],
        "code_challenge_method": "S256",
    }
    if application.is_assistant:
        values["resource"] = ASSISTANT_RESOURCE
    values.update(params)
    sent = {k: v for k, v in values.items() if v is not None}
    query = urlencode(sent, doseq=True)
    return f"{AUTHORIZE_URL}?{query}"


def query(url: str) -> dict[str, list[str]]:
    """The query parameters of ``url``."""
    return parse_qs(urlsplit(url).query, keep_blank_values=True)


def base(url: str) -> str:
    """``url`` without its query."""
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}{parts.path}"


def consent_handle(response: Any) -> str:
    """The link request handle the authorize step redirected with."""
    assert response.status_code == 302, response.content
    location = response["Location"]
    assert base(location) == settings.OAUTH_CONSENT_URL
    values = query(location)
    assert list(values) == ["request"]
    return values["request"][0]


def signed_in(account: "_User", *, mfa_passed: bool = True) -> Client:
    """A browser client that enforces CSRF, signed in as ``account``. For
    an Account with MFA, the session passed the second factor unless
    ``mfa_passed`` is False."""
    client = browser_client()
    # The root conftest's force_login records a passed second factor for
    # an Account with MFA; take that record out for a password-only one.
    client.force_login(account)
    session = client.session
    if mfa_passed:
        pass_mfa(session, account)
    else:
        records = session.get(AUTHENTICATION_METHODS_SESSION_KEY, [])
        session[AUTHENTICATION_METHODS_SESSION_KEY] = [
            record for record in records if record.get("method") != "mfa"
        ]
        session.save()
    return client


def approve(client: Client, handle: str, **headers: str) -> Any:
    return client.post(
        f"{LINK_REQUESTS}/{handle}/approve",
        content_type="application/json",
        headers=headers or csrf_header(client),
    )


def deny(client: Client, handle: str, **headers: str) -> Any:
    return client.post(
        f"{LINK_REQUESTS}/{handle}/deny",
        content_type="application/json",
        headers=headers or csrf_header(client),
    )


def link_request(client: Client, handle: str) -> Any:
    return client.get(f"{LINK_REQUESTS}/{handle}")


def basic_auth(client_id: str, secret: str = LINKING_SECRET) -> str:
    """The HTTP Basic header value for a client's secret."""
    pair = f"{client_id}:{secret}".encode()
    return f"Basic {base64.b64encode(pair).decode()}"


def approved_code(
    client: Client,
    application: PartnerApplication,
    scope: str = "profile:read ratings:read",
) -> tuple[str, str]:
    """Authorize in ``client``'s browser session and, when the consent page
    is shown, approve there; the code and its PKCE verifier."""
    verifier, challenge = pkce()
    response = client.get(authorize_url(application, challenge, scope=scope))
    assert response.status_code == 302, response.content
    location = response["Location"]
    if base(location) == settings.OAUTH_CONSENT_URL:
        approved = approve(client, consent_handle(response))
        assert approved.status_code == 200, approved.content
        location = approved.json()["redirect_to"]
    assert base(location) == LINKING_REDIRECT_URI, location
    return query(location)["code"][0], verifier


def exchange(application: PartnerApplication, code: str, verifier: str) -> Any:
    """The token endpoint's answer to exchanging ``code``."""
    return Client().post(
        TOKEN_URL,
        {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": LINKING_REDIRECT_URI,
            "code_verifier": verifier,
        },
        headers={"Authorization": basic_auth(application.client_id)},
    )


def refresh(application: PartnerApplication, refresh_token: str) -> Any:
    """The token endpoint's answer to refreshing ``refresh_token``."""
    return Client().post(
        TOKEN_URL,
        {"grant_type": "refresh_token", "refresh_token": refresh_token},
        headers={"Authorization": basic_auth(application.client_id)},
    )


def player_tokens(
    application: PartnerApplication,
    account: "_User",
    scope: str = "profile:read ratings:read",
) -> dict[str, Any]:
    """A player's token pair for ``application``, through the real flow:
    sign in, authorize, approve on the consent page (or a remembered
    consent), and exchange the code. The token endpoint's JSON."""
    code, verifier = approved_code(signed_in(account), application, scope)
    issued = exchange(application, code, verifier)
    assert issued.status_code == 200, issued.content
    tokens: dict[str, Any] = issued.json()
    return tokens
