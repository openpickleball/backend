"""The token endpoint for Log in with OPEN (issue #75).

The authorization code and refresh token grants are issued only to a
confidential, approved application that is approved for Log in with OPEN,
with the linking scopes only. PKCE S256 is required, a code works once and
for 60 seconds, refresh tokens rotate, and a replayed refresh token ends
its family. A public client is refused everywhere, and a token is saved
only for a request that matched a client secret. An AI assistant (#942)
is the exception to these rules: ``test_assistant_token`` has its own.

The authorize step comes with the browser flow; these tests create the
grant rows directly, as django-oauth-toolkit stores them. Secrets, codes,
and tokens are made up.
"""

import base64
import hashlib
import secrets
from datetime import timedelta
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest
from django.conf import settings
from django.test import Client
from django.utils import timezone
from oauth2_provider.models import (
    get_access_token_model,
    get_grant_model,
    get_refresh_token_model,
)
from oauthlib.common import Request as OAuthRequest  # type: ignore[import-untyped]

from apps.accounts.tests.factories import UserFactory
from apps.partners.models import PartnerApplication
from apps.partners.oauth import (
    ISSUED_GRANT_TYPES,
    ClientNotAuthenticated,
    PartnerOAuth2Validator,
)
from apps.partners.scopes import ScopeSet
from apps.partners.tests.factories import (
    LINKING_REDIRECT_URI,
    LINKING_SECRET,
    approved_application,
    linking_application,
)

if TYPE_CHECKING:
    from django.contrib.auth.models import _User
    from django.test.client import _MonkeyPatchedWSGIResponse as Response

pytestmark = pytest.mark.django_db

AccessToken = get_access_token_model()
RefreshToken = get_refresh_token_model()
Grant = get_grant_model()

TOKEN_URL = "/oauth/token/"


def _basic(client_id: str, secret: str = LINKING_SECRET) -> str:
    pair = f"{client_id}:{secret}".encode()
    return f"Basic {base64.b64encode(pair).decode()}"


def _challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def _grant(
    application: PartnerApplication,
    *,
    account: "_User | None" = None,
    scope: str = "profile:read ratings:read",
    verifier: str | None = None,
    method: str = "S256",
    expires_in: timedelta = timedelta(seconds=60),
) -> tuple[str, str]:
    """A stored grant, as the authorize step stores it; returns the code
    and the PKCE verifier."""
    verifier = verifier or secrets.token_urlsafe(48)
    code = secrets.token_urlsafe(32)
    challenge = _challenge(verifier) if method == "S256" else verifier
    Grant.objects.create(
        application=application,
        user=account or UserFactory.create(),
        code=code,
        expires=timezone.now() + expires_in,
        redirect_uri=LINKING_REDIRECT_URI,
        scope=scope,
        code_challenge=challenge if method else "",
        code_challenge_method=method,
    )
    return code, verifier


def _exchange(
    application: PartnerApplication,
    code: str,
    verifier: str | None,
    *,
    secret: str = LINKING_SECRET,
    **data: str,
) -> "Response":
    data.setdefault("grant_type", "authorization_code")
    data.setdefault("code", code)
    data.setdefault("redirect_uri", LINKING_REDIRECT_URI)
    if verifier is not None:
        data.setdefault("code_verifier", verifier)
    return Client().post(
        TOKEN_URL,
        data,
        headers={"Authorization": _basic(application.client_id, secret)},
    )


def _refresh(
    application: PartnerApplication, raw: str, *, secret: str = LINKING_SECRET
) -> "Response":
    return Client().post(
        TOKEN_URL,
        {"grant_type": "refresh_token", "refresh_token": raw},
        headers={"Authorization": _basic(application.client_id, secret)},
    )


def _refused(response: "Response", status: int, *errors: str) -> None:
    assert response.status_code == status, response.content
    assert response.json()["error"] in errors
    assert "access_token" not in response.json()


@pytest.fixture
def application() -> PartnerApplication:
    return linking_application()


# Settings.


def test_the_grants_are_issued() -> None:
    assert {
        "client_credentials",
        "authorization_code",
        "refresh_token",
    } == ISSUED_GRANT_TYPES


def test_pkce_is_required_and_codes_live_60_seconds() -> None:
    assert settings.OAUTH2_PROVIDER["PKCE_REQUIRED"] is True
    assert settings.OAUTH2_PROVIDER["AUTHORIZATION_CODE_EXPIRE_SECONDS"] == 60


# The authorization code grant.


def test_a_code_gets_a_token_pair_for_the_player(
    application: PartnerApplication,
) -> None:
    account = UserFactory.create()
    code, verifier = _grant(application, account=account)

    response = _exchange(application, code, verifier)

    assert response.status_code == 200, response.content
    body = response.json()
    assert set(body["scope"].split()) == {"profile:read", "ratings:read"}
    assert body["refresh_token"]
    token = AccessToken.objects.get()
    assert token.user_id == account.pk
    assert token.application_id == application.pk
    assert token.token == ""
    assert RefreshToken.objects.get().user_id == account.pk
    assert not Grant.objects.exists()


def test_a_code_works_once(application: PartnerApplication) -> None:
    code, verifier = _grant(application)
    assert _exchange(application, code, verifier).status_code == 200

    again = _exchange(application, code, verifier)

    _refused(again, 400, "invalid_grant")
    assert AccessToken.objects.count() == 1


def test_an_expired_code_is_refused(application: PartnerApplication) -> None:
    code, verifier = _grant(application, expires_in=timedelta(seconds=-1))

    _refused(_exchange(application, code, verifier), 400, "invalid_grant")
    assert not AccessToken.objects.exists()


def test_a_wrong_verifier_is_refused(application: PartnerApplication) -> None:
    code, _ = _grant(application)

    response = _exchange(application, code, secrets.token_urlsafe(48))

    _refused(response, 400, "invalid_grant")
    assert not AccessToken.objects.exists()


def test_a_missing_verifier_is_refused(application: PartnerApplication) -> None:
    code, _ = _grant(application)

    _refused(_exchange(application, code, None), 400, "invalid_request")
    assert not AccessToken.objects.exists()


@pytest.mark.parametrize("method", ["plain", ""])
def test_a_code_without_an_s256_challenge_is_refused(
    application: PartnerApplication, method: str
) -> None:
    code, verifier = _grant(application, method=method)

    response = _exchange(application, code, verifier)

    _refused(response, 400, "invalid_grant", "invalid_request")
    assert not AccessToken.objects.exists()


def test_another_redirect_uri_is_refused(application: PartnerApplication) -> None:
    code, verifier = _grant(application)

    response = _exchange(
        application,
        code,
        verifier,
        redirect_uri=f"{LINKING_REDIRECT_URI}/",
    )

    _refused(response, 400, "invalid_request", "invalid_grant")
    assert not AccessToken.objects.exists()


def test_another_applications_code_is_refused(
    application: PartnerApplication,
) -> None:
    other = linking_application()
    code, verifier = _grant(other)

    _refused(_exchange(application, code, verifier), 400, "invalid_grant")
    assert Grant.objects.filter(application=other).exists()


@pytest.mark.parametrize(
    "scope",
    [
        "matches:write",
        "profile:read matches:read",
        "webhooks:manage",
        "",
        "profile:read profile:read",
    ],
)
def test_a_code_never_carries_a_scope_outside_the_linking_scopes(
    application: PartnerApplication, scope: str
) -> None:
    code, verifier = _grant(application, scope=scope)

    _refused(_exchange(application, code, verifier), 400, "invalid_grant")
    assert not AccessToken.objects.exists()


def test_a_read_only_platform_gets_profile_read() -> None:
    application = linking_application(scope_set=ScopeSet.READ_ONLY)
    code, verifier = _grant(application, scope="profile:read")

    response = _exchange(application, code, verifier)

    assert response.status_code == 200
    assert response.json()["scope"] == "profile:read"


def test_a_code_of_an_inactive_account_is_refused(
    application: PartnerApplication,
) -> None:
    code, verifier = _grant(application, account=UserFactory.create(is_active=False))

    _refused(_exchange(application, code, verifier), 400, "invalid_grant")


def test_a_wrong_secret_is_refused(application: PartnerApplication) -> None:
    code, verifier = _grant(application)
    wrong = "made-up-wrong-secret-value"

    response = _exchange(application, code, verifier, secret=wrong)

    _refused(response, 401, "invalid_client")
    assert wrong not in response.content.decode()
    assert Grant.objects.exists()


def test_a_code_without_client_authentication_is_refused(
    application: PartnerApplication,
) -> None:
    code, verifier = _grant(application)

    response = Client().post(
        TOKEN_URL,
        {
            "grant_type": "authorization_code",
            "code": code,
            "code_verifier": verifier,
            "redirect_uri": LINKING_REDIRECT_URI,
            "client_id": application.client_id,
        },
    )

    _refused(response, 401, "invalid_client")
    assert not AccessToken.objects.exists()


# The gate: approved, confidential, linking-approved.


def _without_linking(application: PartnerApplication) -> None:
    PartnerApplication.objects.filter(pk=application.pk).update(
        linking_approved_at=None, linking_approved_by=None
    )


def test_an_application_not_approved_for_linking_is_refused(
    application: PartnerApplication,
) -> None:
    code, verifier = _grant(application)
    _without_linking(application)

    _refused(_exchange(application, code, verifier), 400, "unauthorized_client")
    assert not AccessToken.objects.exists()


def test_a_suspended_application_is_refused(application: PartnerApplication) -> None:
    code, verifier = _grant(application)
    PartnerApplication.objects.filter(pk=application.pk).update(
        suspended_at=timezone.now()
    )

    _refused(_exchange(application, code, verifier), 400, "unauthorized_client")


def test_a_client_credentials_application_without_linking_is_refused() -> None:
    application = approved_application(
        client_secret=LINKING_SECRET, redirect_uris=LINKING_REDIRECT_URI
    )
    code, verifier = _grant(application)

    _refused(_exchange(application, code, verifier), 400, "unauthorized_client")


def _public(application: PartnerApplication) -> None:
    PartnerApplication.objects.filter(pk=application.pk).update(
        client_type=PartnerApplication.CLIENT_PUBLIC
    )


def test_a_public_client_is_refused_even_with_its_secret(
    application: PartnerApplication,
) -> None:
    code, verifier = _grant(application)
    _public(application)

    _refused(_exchange(application, code, verifier), 401, "invalid_client")
    assert not AccessToken.objects.exists()


def test_a_public_client_without_a_secret_is_refused(
    application: PartnerApplication,
) -> None:
    code, verifier = _grant(application)
    _public(application)

    response = Client().post(
        TOKEN_URL,
        {
            "grant_type": "authorization_code",
            "code": code,
            "code_verifier": verifier,
            "redirect_uri": LINKING_REDIRECT_URI,
            "client_id": application.client_id,
        },
    )

    _refused(response, 401, "invalid_client")
    assert not AccessToken.objects.exists()


def test_a_public_client_gets_no_client_credentials_token(
    application: PartnerApplication,
) -> None:
    _public(application)

    response = Client().post(
        TOKEN_URL,
        {"grant_type": "client_credentials", "scope": "ratings:read"},
        headers={"Authorization": _basic(application.client_id)},
    )

    _refused(response, 401, "invalid_client")


def test_client_credentials_still_follow_the_scope_set() -> None:
    application = linking_application(scope_set=ScopeSet.READ_ONLY)

    response = Client().post(
        TOKEN_URL,
        {"grant_type": "client_credentials", "scope": "profile:read"},
        headers={"Authorization": _basic(application.client_id)},
    )

    _refused(response, 400, "invalid_scope")


# Refresh tokens.


def _pair(application: PartnerApplication, **kwargs: Any) -> dict[str, Any]:
    code, verifier = _grant(application, **kwargs)
    response = _exchange(application, code, verifier)
    assert response.status_code == 200, response.content
    body: dict[str, Any] = response.json()
    return body


def test_a_refresh_rotates(application: PartnerApplication) -> None:
    first = _pair(application)

    response = _refresh(application, first["refresh_token"])

    assert response.status_code == 200, response.content
    body = response.json()
    assert body["refresh_token"] != first["refresh_token"]
    assert body["access_token"] != first["access_token"]
    assert set(body["scope"].split()) == {"profile:read", "ratings:read"}
    assert RefreshToken.objects.filter(revoked__isnull=True).count() == 1


def test_a_replayed_refresh_token_ends_the_family(
    application: PartnerApplication,
) -> None:
    first = _pair(application)
    second = _refresh(application, first["refresh_token"]).json()

    replay = _refresh(application, first["refresh_token"])

    _refused(replay, 400, "invalid_grant")
    assert not RefreshToken.objects.filter(revoked__isnull=True).exists()
    _refused(_refresh(application, second["refresh_token"]), 400, "invalid_grant")
    checksum = hashlib.sha256(second["access_token"].encode()).hexdigest()
    assert not AccessToken.objects.filter(token_checksum=checksum).exists()


def test_a_refresh_after_linking_is_withdrawn_is_refused(
    application: PartnerApplication,
) -> None:
    first = _pair(application)
    _without_linking(application)

    _refused(_refresh(application, first["refresh_token"]), 400, "unauthorized_client")


def test_a_refresh_of_an_inactive_account_is_refused(
    application: PartnerApplication,
) -> None:
    account = UserFactory.create()
    first = _pair(application, account=account)
    type(account).objects.filter(pk=account.pk).update(is_active=False)

    _refused(_refresh(application, first["refresh_token"]), 400, "invalid_grant")


def test_a_refresh_by_another_application_is_refused(
    application: PartnerApplication,
) -> None:
    first = _pair(application)
    other = linking_application()

    _refused(_refresh(other, first["refresh_token"]), 400, "invalid_grant")


def test_a_refresh_keeps_only_linking_scopes(application: PartnerApplication) -> None:
    first = _pair(application, scope="profile:read")
    # A stored token that somehow holds a scope outside the linking scopes.
    AccessToken.objects.update(scope="profile:read matches:write")

    response = _refresh(application, first["refresh_token"])

    assert response.status_code == 200
    assert response.json()["scope"] == "profile:read"


def test_a_refresh_naming_eligibility_never_adds_it(
    application: PartnerApplication,
) -> None:
    # A token from before eligibility:read (issue #563).
    first = _pair(application)

    response = Client().post(
        TOKEN_URL,
        {
            "grant_type": "refresh_token",
            "refresh_token": first["refresh_token"],
            "scope": "eligibility:read profile:read ratings:read",
        },
        headers={"Authorization": _basic(application.client_id)},
    )

    _refused(response, 400, "invalid_scope")
    assert not AccessToken.objects.filter(scope__contains="eligibility").exists()


def test_a_refresh_by_a_public_client_is_refused(
    application: PartnerApplication,
) -> None:
    first = _pair(application)
    _public(application)

    _refused(_refresh(application, first["refresh_token"]), 401, "invalid_client")


# The validator.


def _oauth_request(
    application: PartnerApplication | None,
    uri: str = "https://api.example.com/oauth/token/",
    **values: Any,
) -> Any:
    request = OAuthRequest(uri)
    request.client = application
    for name, value in values.items():
        setattr(request, name, value)
    return request


def test_a_token_save_with_no_matched_secret_is_refused(
    application: PartnerApplication,
) -> None:
    request = _oauth_request(
        application,
        grant_type="authorization_code",
        user=UserFactory.create(),
        scopes=["profile:read"],
    )
    token = {
        "access_token": secrets.token_urlsafe(32),
        "refresh_token": secrets.token_urlsafe(32),
        "scope": "profile:read",
        "expires_in": 3600,
        "token_type": "Bearer",
    }

    with pytest.raises(ClientNotAuthenticated) as raised:
        PartnerOAuth2Validator().save_bearer_token(token, request)

    assert raised.value.status_code == 401
    assert raised.value.error == "invalid_client"
    assert raised.value.headers["Cache-Control"] == "no-store"
    assert not AccessToken.objects.exists()
    assert not RefreshToken.objects.exists()


def test_a_token_save_for_no_partner_application_is_refused() -> None:
    request = _oauth_request(None, grant_type="client_credentials")
    token = {
        "access_token": secrets.token_urlsafe(32),
        "scope": "ratings:read",
        "expires_in": 3600,
        "token_type": "Bearer",
    }

    with pytest.raises(ClientNotAuthenticated):
        PartnerOAuth2Validator().save_bearer_token(token, request)

    assert not AccessToken.objects.exists()


def test_code_is_the_only_response_type_and_only_through_the_gate(
    application: PartnerApplication,
) -> None:
    validator = PartnerOAuth2Validator()
    request = _oauth_request(application)

    assert validator.validate_response_type(
        application.client_id, "code", application, request
    )
    for response_type in ["token", "id_token", "code token", "code id_token"]:
        assert not validator.validate_response_type(
            application.client_id, response_type, application, request
        )
    plain = approved_application(redirect_uris=LINKING_REDIRECT_URI)
    assert not validator.validate_response_type(
        plain.client_id, "code", plain, _oauth_request(plain)
    )


def test_a_public_client_is_unknown_at_authorize(
    application: PartnerApplication,
) -> None:
    validator = PartnerOAuth2Validator()
    assert validator.validate_client_id(application.client_id, _oauth_request(None))
    _public(application)

    assert not validator.validate_client_id(application.client_id, _oauth_request(None))


@pytest.mark.parametrize(
    ("scopes", "allowed"),
    [
        (["profile:read"], True),
        (["profile:read", "ratings:read"], True),
        (["ratings:read"], True),
        (["matches:write"], False),
        (["profile:read", "webhooks:manage"], False),
        ([], False),
        (["profile:read", "profile:read"], False),
    ],
)
def test_authorize_scopes_are_linking_scopes(
    application: PartnerApplication, scopes: list[str], allowed: bool
) -> None:
    # The endpoint picks the rules, never a parameter (review round 2).
    request = _oauth_request(
        application, "https://api.example.com/oauth/authorize/", response_type="code"
    )

    assert (
        PartnerOAuth2Validator().validate_scopes(
            application.client_id, scopes, application, request
        )
        is allowed
    )


def test_client_authentication_is_always_required(
    application: PartnerApplication,
) -> None:
    request = _oauth_request(None, client_id=application.client_id)
    _public(application)

    assert PartnerOAuth2Validator().client_authentication_required(request)
    assert not PartnerOAuth2Validator().authenticate_client_id(
        application.client_id, request
    )


def test_an_unauthenticated_application_is_never_a_namespace() -> None:
    # The validator reads only these attributes from a client it did not
    # load; a stand-in is never a Partner Application.
    stand_in = SimpleNamespace(client_type="confidential", is_approved=True)
    request = _oauth_request(None, response_type="code")

    assert not PartnerOAuth2Validator().validate_response_type(
        "made-up-client", "code", stand_in, request
    )
