"""Log in with OPEN end to end, through the real browser path (issue #75).

A player signs in through allauth's headless browser API (password, then
the second factor), the platform sends the browser to
``/oauth/authorize/``, the PWA approves through the consent API with
CSRF, and the platform exchanges the code at ``/oauth/token/`` with its
secret and PKCE verifier, then refreshes. A code works once, for 60
seconds, with its verifier; a replayed refresh token ends its family.
Made-up data only.
"""

import base64
from datetime import timedelta
from typing import TYPE_CHECKING, Any

import pytest
from allauth.account.models import EmailAddress
from django.conf import settings
from django.core.cache import cache
from django.test import Client
from django.utils import timezone
from oauth2_provider.models import (
    get_access_token_model,
    get_grant_model,
    get_refresh_token_model,
)

from apps.accounts.tests.factories import UserFactory, enroll_totp, totp_code
from apps.accounts.tests.headless import BROWSER, PASSWORD, HeadlessSession
from apps.partners.models import LinkRequest, PartnerApplication
from apps.partners.tests.factories import (
    LINKING_REDIRECT_URI,
    LINKING_SECRET,
    linking_application,
)
from apps.partners.tests.linking_flow import (
    authorize_url,
    base,
    consent_handle,
    pkce,
    query,
)
from apps.players.tests.factories import PlayerFactory

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

pytestmark = pytest.mark.django_db

AccessToken = get_access_token_model()
RefreshToken = get_refresh_token_model()
Grant = get_grant_model()

TOKEN_URL = "/oauth/token/"
LINK_REQUESTS = "/api/v1/me/link-requests"


@pytest.fixture(autouse=True)
def _setup(settings: Any) -> None:
    cache.clear()
    settings.MFA_TOTP_TOLERANCE = 1


@pytest.fixture
def application() -> PartnerApplication:
    return linking_application()


def _account(**fields: Any) -> "_User":
    account = UserFactory.create(password=PASSWORD, **fields)
    EmailAddress.objects.create(
        user=account, email=account.email, verified=True, primary=True
    )
    PlayerFactory.create(account=account)
    return account


def _signed_in_with_totp() -> tuple["_User", HeadlessSession]:
    account = _account()
    secret = enroll_totp(account).secret
    session = HeadlessSession(BROWSER)
    response = session.mfa_login(account.email, totp_code(secret))
    assert response.status_code == 200, response.content
    return account, session


def _basic(client_id: str, secret: str = LINKING_SECRET) -> str:
    pair = f"{client_id}:{secret}".encode()
    return f"Basic {base64.b64encode(pair).decode()}"


def _token(application: PartnerApplication, **data: str) -> Any:
    return Client().post(
        TOKEN_URL, data, headers={"Authorization": _basic(application.client_id)}
    )


def _exchange(application: PartnerApplication, code: str, verifier: str | None) -> Any:
    data = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": LINKING_REDIRECT_URI,
    }
    if verifier is not None:
        data["code_verifier"] = verifier
    return _token(application, **data)


def _refresh(application: PartnerApplication, refresh_token: str) -> Any:
    return _token(application, grant_type="refresh_token", refresh_token=refresh_token)


def _approved_code(
    session: HeadlessSession, application: PartnerApplication
) -> tuple[str, str]:
    """Authorize and approve in the browser; the code and its verifier."""
    verifier, challenge = pkce()
    handle = consent_handle(session.client.get(authorize_url(application, challenge)))
    shown = session.client.get(f"{LINK_REQUESTS}/{handle}")
    assert shown.status_code == 200, shown.content
    response = session.client.post(
        f"{LINK_REQUESTS}/{handle}/approve",
        content_type="application/json",
        headers=session._headers(),
    )
    assert response.status_code == 200, response.content
    redirect_to = response.json()["redirect_to"]
    assert base(redirect_to) == LINKING_REDIRECT_URI
    return query(redirect_to)["code"][0], verifier


def test_the_whole_flow_issues_rotating_player_tokens(
    application: PartnerApplication,
) -> None:
    account, session = _signed_in_with_totp()
    code, verifier = _approved_code(session, application)

    issued = _exchange(application, code, verifier)

    assert issued.status_code == 200, issued.content
    body = issued.json()
    assert body["scope"] == "profile:read ratings:read"
    assert body["refresh_token"]
    token = AccessToken.objects.get()
    assert token.user == account
    assert token.application == application
    assert not Grant.objects.exists()
    assert not LinkRequest.objects.exists()

    refreshed = _refresh(application, body["refresh_token"])

    assert refreshed.status_code == 200, refreshed.content
    rotated = refreshed.json()
    assert rotated["refresh_token"] != body["refresh_token"]
    assert rotated["scope"] == "profile:read ratings:read"

    replay = _refresh(application, body["refresh_token"])

    assert replay.status_code == 400
    assert replay.json()["error"] == "invalid_grant"
    after_replay = _refresh(application, rotated["refresh_token"])
    assert after_replay.status_code == 400
    assert after_replay.json()["error"] == "invalid_grant"
    assert not RefreshToken.objects.filter(revoked__isnull=True).exists()


def test_a_code_works_once(application: PartnerApplication) -> None:
    _, session = _signed_in_with_totp()
    code, verifier = _approved_code(session, application)

    assert _exchange(application, code, verifier).status_code == 200
    second = _exchange(application, code, verifier)

    assert second.status_code == 400
    assert second.json()["error"] == "invalid_grant"
    assert AccessToken.objects.count() == 1


def test_a_code_lives_sixty_seconds(application: PartnerApplication) -> None:
    _, session = _signed_in_with_totp()
    code, verifier = _approved_code(session, application)
    grant = Grant.objects.get()
    assert settings.OAUTH2_PROVIDER["AUTHORIZATION_CODE_EXPIRE_SECONDS"] == 60
    Grant.objects.filter(pk=grant.pk).update(
        expires=timezone.now() - timedelta(seconds=1)
    )

    response = _exchange(application, code, verifier)

    assert response.status_code == 400
    assert response.json()["error"] == "invalid_grant"
    assert not AccessToken.objects.exists()


def test_a_wrong_verifier_gets_invalid_grant(application: PartnerApplication) -> None:
    _, session = _signed_in_with_totp()
    code, _ = _approved_code(session, application)

    response = _exchange(application, code, pkce()[0])

    assert response.status_code == 400
    assert response.json()["error"] == "invalid_grant"
    assert not AccessToken.objects.exists()


def test_a_missing_verifier_is_refused(application: PartnerApplication) -> None:
    _, session = _signed_in_with_totp()
    code, _ = _approved_code(session, application)

    response = _exchange(application, code, None)

    assert response.status_code == 400
    assert response.json()["error"] in {"invalid_request", "invalid_grant"}
    assert not AccessToken.objects.exists()


def test_another_client_cannot_exchange_the_code(
    application: PartnerApplication,
) -> None:
    _, session = _signed_in_with_totp()
    code, verifier = _approved_code(session, application)
    other = linking_application()

    response = _exchange(other, code, verifier)

    assert response.status_code == 400
    assert response.json()["error"] == "invalid_grant"
    assert not AccessToken.objects.exists()


def test_a_password_only_login_stops_before_consent(
    application: PartnerApplication,
) -> None:
    account = _account()
    enroll_totp(account)
    session = HeadlessSession(BROWSER)
    session.login(account.email)
    url = authorize_url(application)

    response = session.client.get(url)

    assert response.status_code == 302
    assert base(response["Location"]) == settings.OAUTH_SIGN_IN_URL
    assert query(response["Location"]) == {"next": [url]}
    assert not LinkRequest.objects.exists()


def test_a_session_from_before_two_factor_stops_before_consent(
    application: PartnerApplication,
) -> None:
    account = _account()
    session = HeadlessSession(BROWSER)
    assert session.login(account.email).status_code == 200
    enroll_totp(account)
    url = authorize_url(application)

    response = session.client.get(url)

    assert response.status_code == 302
    assert base(response["Location"]) == settings.OAUTH_SIGN_IN_URL
    assert not LinkRequest.objects.exists()


def test_a_player_without_two_factor_completes_the_flow(
    application: PartnerApplication,
) -> None:
    account = _account()
    session = HeadlessSession(BROWSER)
    assert session.login(account.email).status_code == 200

    code, verifier = _approved_code(session, application)

    assert _exchange(application, code, verifier).status_code == 200
    assert AccessToken.objects.get().user == account
