"""Helpers for the Log in with OPEN browser flow tests (issue #75).

The authorize URL, a PKCE pair, signed-in browser clients, and the
consent API paths. Made-up data only.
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
from apps.partners.tests.factories import LINKING_REDIRECT_URI

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

AUTHORIZE_URL = "/oauth/authorize/"
LINK_REQUESTS = "/api/v1/me/link-requests"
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
    """The authorize URL for ``application``. A parameter set to None is
    left out."""
    values: dict[str, Any] = {
        "response_type": "code",
        "client_id": application.client_id,
        "redirect_uri": LINKING_REDIRECT_URI,
        "scope": "profile:read ratings:read",
        "state": STATE,
        "code_challenge": challenge if challenge is not None else pkce()[1],
        "code_challenge_method": "S256",
    }
    values.update(params)
    query = urlencode({k: v for k, v in values.items() if v is not None})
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
