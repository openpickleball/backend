"""Log in with OPEN in the local partner sandbox (#597).

The seeded application is approved for Log in with OPEN with one https
redirect URI, and every seeded player signs in with the published
sandbox password, so a partner can try account linking end to end
against the sandbox. The flow below uses the real headless login, the
authorize step, the consent API, and the token endpoint: no test
shortcut on the player's side. Made-up data only.
"""

import base64
import hashlib
import secrets
from collections.abc import Iterator
from io import StringIO
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest
from allauth.account.models import EmailAddress
from allauth.mfa.models import Authenticator
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.management import call_command
from django.test import Client, override_settings

from apps.accounts.agreements import agreements_pending
from apps.accounts.tests.headless import BROWSER, browser_client, csrf_header, login
from apps.partners.approval import linking_problem
from apps.partners.models import PartnerApplication
from apps.partners.scopes import linking_scopes_for
from apps.platform_links.models import PlatformPlayerLink
from apps.sandbox import seed

pytestmark = [pytest.mark.django_db, pytest.mark.match_age_limit]

SANDBOX = {"OPEN_SANDBOX": True, "DEBUG": True}
LINKING_SCOPES = ["eligibility:read", "profile:read", "ratings:read"]
STATE = "made-up-sandbox-state"


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    # allauth's login limits and the partner throttle live in the cache.
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def seeded() -> Iterator[str]:
    with override_settings(**SANDBOX):
        out = StringIO()
        call_command("sandbox_setup", stdout=out)
        yield out.getvalue()


def _application() -> PartnerApplication:
    return PartnerApplication.objects.get(client_id=seed.SANDBOX_CLIENT_ID)


# Criterion 1: the application.


def test_the_application_is_approved_for_log_in_with_open(seeded: str) -> None:
    application = _application()

    assert application.is_sandbox is True
    assert application.client_type == PartnerApplication.CLIENT_CONFIDENTIAL
    assert application.redirect_uris == "https://localhost:8443/callback"
    assert seed.SANDBOX_REDIRECT_URI == "https://localhost:8443/callback"
    assert application.linking_approved_at is not None
    assert application.linking_approved_by_id is not None
    assert application.linking_first_approved_at is None
    assert application.linking_first_approved_by_id is None
    assert linking_problem(application) is None
    assert sorted(scope.value for scope in linking_scopes_for(application)) == (
        LINKING_SCOPES
    )


def test_the_linking_approval_is_inert_outside_a_sandbox(seeded: str) -> None:
    application = _application()

    with override_settings(OPEN_SANDBOX=False):
        assert linking_scopes_for(application) == frozenset()


# Criterion 2: the player Accounts.


def test_every_player_signs_in_with_the_published_password(seeded: str) -> None:
    accounts = get_user_model().objects
    for spec in seed.SANDBOX_PLAYERS:
        account = accounts.get_by_natural_key(spec.email)
        assert spec.email == f"{spec.platform_player_id}@sandbox.invalid"
        assert account.check_password(seed.SANDBOX_PLAYER_PASSWORD)
        assert EmailAddress.objects.filter(
            user=account, email=spec.email, verified=True, primary=True
        ).exists()
        assert not Authenticator.objects.filter(user=account).exists()
    player_emails = [spec.email for spec in seed.SANDBOX_PLAYERS]
    assert (
        not accounts.filter(email__in=player_emails)
        .filter(agreements_pending())
        .exists()
    )


def test_the_owner_and_moderator_keep_unusable_passwords(seeded: str) -> None:
    accounts = get_user_model().objects

    for email in (seed.OWNER_EMAIL, seed.MODERATOR_EMAIL):
        assert not accounts.get_by_natural_key(email).has_usable_password()


# Criterion 3: the flow end to end.


def _pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def _query(url: str) -> dict[str, list[str]]:
    return parse_qs(urlsplit(url).query, keep_blank_values=True)


def _base(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}{parts.path}"


def _signed_in(email: str, password: str | None = None) -> Any:
    """A browser client and its answer to the headless password login,
    with the published player password unless ``password`` is given."""
    client = browser_client()
    if password is None:
        password = seed.SANDBOX_PLAYER_PASSWORD
    response = login(client, BROWSER, email, password, **csrf_header(client))
    return client, response


def _authorize(client: Client, challenge: str) -> Any:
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


def _consent(client: Client, action: str, authorized: Any) -> Any:
    assert authorized.status_code == 302, authorized.content
    location = authorized["Location"]
    assert _base(location) == settings.OAUTH_CONSENT_URL
    handle = _query(location)["request"][0]
    return client.post(
        f"/api/v1/me/link-requests/{handle}/{action}",
        content_type="application/json",
        headers=csrf_header(client),
    )


def _exchange(code: str, verifier: str) -> Any:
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


def _code(platform_player_id: str) -> str:
    return (
        PlatformPlayerLink.objects.select_related("player")
        .get(platform_player_id=platform_player_id)
        .player.public_code
    )


@pytest.mark.parametrize("platform_player_id", ["sandbox-player-1", "sandbox-player-9"])
def test_a_seeded_player_links_end_to_end(seeded: str, platform_player_id: str) -> None:
    with override_settings(**SANDBOX):
        client, signed_in = _signed_in(f"{platform_player_id}@sandbox.invalid")
        assert signed_in.status_code == 200, signed_in.content
        verifier, challenge = _pkce()

        approved = _consent(client, "approve", _authorize(client, challenge))

        assert approved.status_code == 200, approved.content
        redirect_to = approved.json()["redirect_to"]
        assert _base(redirect_to) == seed.SANDBOX_REDIRECT_URI
        assert _query(redirect_to)["state"] == [STATE]
        issued = _exchange(_query(redirect_to)["code"][0], verifier)
        assert issued.status_code == 200, issued.content
        assert sorted(issued.json()["scope"].split()) == LINKING_SCOPES
        player = Client(
            headers={"Authorization": f"Bearer {issued.json()['access_token']}"}
        )

        me = player.get("/api/v1/me")
        eligibility = player.get("/api/v1/me/eligibility")
        linked = player.put(
            "/api/v1/me/platform-link",
            {"platform_player_id": "made-up-partner-player-1"},
            content_type="application/json",
        )

        assert me.status_code == 200, me.content
        assert me.json()["player"] == _code(platform_player_id)
        assert eligibility.status_code == 200, eligibility.content
        assert linked.status_code == 201, linked.content


def test_the_token_endpoint_refuses_the_code_outside_a_sandbox(seeded: str) -> None:
    with override_settings(**SANDBOX):
        client, signed_in = _signed_in("sandbox-player-3@sandbox.invalid")
        assert signed_in.status_code == 200, signed_in.content
        verifier, challenge = _pkce()
        approved = _consent(client, "approve", _authorize(client, challenge))
        assert approved.status_code == 200, approved.content
        code = _query(approved.json()["redirect_to"])["code"][0]

    with override_settings(OPEN_SANDBOX=False, DEBUG=True):
        refused = _exchange(code, verifier)

    assert refused.status_code == 400, refused.content
    assert "access_token" not in refused.json()


def test_a_wrong_password_is_refused(seeded: str) -> None:
    with override_settings(**SANDBOX):
        _, response = _signed_in(
            "sandbox-player-1@sandbox.invalid", "made-up-wrong-password"
        )

    assert response.status_code == 400, response.content


def test_deny_returns_access_denied_to_the_redirect_uri(seeded: str) -> None:
    with override_settings(**SANDBOX):
        client, signed_in = _signed_in("sandbox-player-2@sandbox.invalid")
        assert signed_in.status_code == 200, signed_in.content

        denied = _consent(client, "deny", _authorize(client, _pkce()[1]))

    assert denied.status_code == 200, denied.content
    redirect_to = denied.json()["redirect_to"]
    assert _base(redirect_to) == seed.SANDBOX_REDIRECT_URI
    assert _query(redirect_to)["error"] == ["access_denied"]


# Criterion 4: the output.


def test_the_output_names_how_to_log_in_with_open(seeded: str) -> None:
    lines = seeded.splitlines()

    assert "Authorize URL:  http://localhost:5173/oauth/authorize/" in lines
    assert "Redirect URI:   https://localhost:8443/callback" in lines
    assert f"Linking scopes: {' '.join(LINKING_SCOPES)}" in lines
    assert f"Player password: {seed.SANDBOX_PLAYER_PASSWORD}" in lines
    for spec in seed.SANDBOX_PLAYERS:
        line = next(line for line in lines if spec.platform_player_id + " " in line)
        assert spec.email in line
    assert "pbkdf2" not in seeded
    assert "argon2" not in seeded
