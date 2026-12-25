"""The token endpoint: client credentials, scopes, and lifetimes (issue #28).

Only an approved Partner Application gets a token, only by the client
credentials grant, and only with scopes from its Scope Set, named in the
request. Every refusal is checked for its status and OAuth error, and
that no access token row was created. Secrets and tokens are made up.
"""

import base64
import hashlib
import secrets
import uuid
from datetime import timedelta
from typing import TYPE_CHECKING, Any

import pytest
from django.test import Client, override_settings
from django.utils import timezone
from django.views import View
from oauth2_provider import oauth2_validators
from oauth2_provider.models import (
    get_access_token_model,
    get_refresh_token_model,
    set_token_value,
)

from apps.accounts.tests.factories import UserFactory
from apps.partners.models import PartnerApplication
from apps.partners.scopes import Scope, ScopeSet
from apps.partners.tests.factories import (
    PartnerApplicationFactory,
    approve,
    approved_application,
    linking_application,
)
from apps.partners.views import RevokeTokenView, TokenView

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse as Response

pytestmark = pytest.mark.django_db

AccessToken = get_access_token_model()
RefreshToken = get_refresh_token_model()

TOKEN_URL = "/oauth/token/"
SECRET = "made-up-client-secret-for-tests-only"
DEVICE_CODE = "urn:ietf:params:oauth:grant-type:device_code"


def _basic(client_id: str, secret: str = SECRET) -> str:
    pair = f"{client_id}:{secret}".encode()
    return f"Basic {base64.b64encode(pair).decode()}"


def _request(
    application: PartnerApplication,
    secret: str = SECRET,
    **data: str,
) -> "Response":
    data.setdefault("grant_type", "client_credentials")
    return Client().post(
        TOKEN_URL,
        data,
        headers={"Authorization": _basic(application.client_id, secret)},
    )


def _assert_refused(
    response: "Response", status: int, error: str, *secrets_sent: str
) -> None:
    assert response.status_code == status, response.content
    assert response.json()["error"] == error
    assert "access_token" not in response.json()
    assert AccessToken.objects.count() == 0
    for value in (SECRET, *secrets_sent):
        assert value not in response.content.decode()
        assert all(value not in header for header in response.headers.values())


@pytest.fixture
def submitter() -> PartnerApplication:
    return approved_application(scope_set=ScopeSet.SUBMITTER, client_secret=SECRET)


@pytest.fixture
def linking() -> PartnerApplication:
    """Approved for Log in with OPEN (#75), so it may refresh a player's
    token."""
    return linking_application(scope_set=ScopeSet.SUBMITTER, client_secret=SECRET)


@pytest.fixture
def read_only() -> PartnerApplication:
    return approved_application(scope_set=ScopeSet.READ_ONLY, client_secret=SECRET)


@pytest.fixture
def results_only() -> PartnerApplication:
    return approved_application(scope_set=ScopeSet.RESULTS_ONLY, client_secret=SECRET)


# Issued.


def test_a_granted_scope_gets_a_token(submitter: PartnerApplication) -> None:
    response = _request(submitter, scope="matches:write")

    assert response.status_code == 200
    body = response.json()
    assert body["token_type"] == "Bearer"
    assert body["scope"] == "matches:write"
    assert body["expires_in"] == 3600
    assert "refresh_token" not in body
    token = AccessToken.objects.get()
    assert token.application_id == submitter.pk
    assert token.scope == "matches:write"
    assert token.user_id is None


def test_several_granted_scopes_get_one_token(submitter: PartnerApplication) -> None:
    response = _request(submitter, scope="matches:read matches:write ratings:read")

    assert response.status_code == 200
    assert set(response.json()["scope"].split()) == {
        "matches:read",
        "matches:write",
        "ratings:read",
    }


@pytest.mark.parametrize("scope", [Scope.RATINGS_READ, Scope.WEBHOOKS_MANAGE])
def test_read_only_gets_its_scopes(read_only: PartnerApplication, scope: Scope) -> None:
    response = _request(read_only, scope=scope.value)

    assert response.status_code == 200
    assert response.json()["scope"] == scope.value


@pytest.mark.parametrize(
    "scope", ["matches:read", "matches:write", "matches:read matches:write"]
)
def test_results_only_gets_its_scopes(
    results_only: PartnerApplication, scope: str
) -> None:
    response = _request(results_only, scope=scope)

    assert response.status_code == 200
    assert set(response.json()["scope"].split()) == set(scope.split())


def test_credentials_in_the_body_work_too(submitter: PartnerApplication) -> None:
    response = Client().post(
        TOKEN_URL,
        {
            "grant_type": "client_credentials",
            "client_id": submitter.client_id,
            "client_secret": SECRET,
            "scope": "ratings:read",
        },
    )

    assert response.status_code == 200


def test_the_token_is_stored_hashed(submitter: PartnerApplication) -> None:
    raw = _request(submitter, scope="ratings:read").json()["access_token"]

    token = AccessToken.objects.get()
    assert token.token == ""
    assert token.token_checksum == hashlib.sha256(raw.encode()).hexdigest()
    stored = AccessToken.objects.filter(pk=token.pk).values()[0]
    assert all(raw not in str(value) for value in stored.values())


def test_the_lifetime_comes_from_the_settings(
    submitter: PartnerApplication, settings: Any
) -> None:
    provider = {
        **settings.OAUTH2_PROVIDER,
        "ACCESS_TOKEN_EXPIRE_SECONDS": 120,
        # The view caches django-oauth-toolkit's server, lifetime included.
        "ALWAYS_RELOAD_OAUTHLIB_CORE": True,
    }
    with override_settings(OAUTH2_PROVIDER=provider):
        before = timezone.now()
        response = _request(submitter, scope="ratings:read")

    assert response.json()["expires_in"] == 120
    expires = AccessToken.objects.get().expires
    assert before + timedelta(seconds=119) <= expires
    assert expires <= timezone.now() + timedelta(seconds=120)


# Scopes.


@pytest.mark.parametrize(
    "scope",
    ["matches:write", "matches:read", "profile:read", "ratings:read matches:write"],
)
def test_read_only_cannot_get_a_scope_outside_its_set(
    read_only: PartnerApplication, scope: str
) -> None:
    _assert_refused(_request(read_only, scope=scope), 400, "invalid_scope")


@pytest.mark.parametrize(
    "scope",
    [
        "ratings:read",
        "webhooks:manage",
        "profile:read",
        "eligibility:read",
        "matches:write ratings:read",
        "matches:read matches:write webhooks:manage",
    ],
)
def test_results_only_cannot_get_a_scope_outside_its_set(
    results_only: PartnerApplication, scope: str
) -> None:
    _assert_refused(_request(results_only, scope=scope), 400, "invalid_scope")


@pytest.mark.parametrize(
    "scope",
    [
        "read",
        "write",
        "read write",
        "__all__",
        "*",
        "admin",
        "MATCHES:WRITE",
        "matches:writer",
        "matches:write,matches:read",
        "matches:read admin",
    ],
)
def test_an_unknown_scope_is_refused(submitter: PartnerApplication, scope: str) -> None:
    _assert_refused(_request(submitter, scope=scope), 400, "invalid_scope")


@pytest.mark.parametrize(
    "scope", ["ratings:read ratings:read", "ratings:read webhooks:manage ratings:read"]
)
def test_a_scope_named_twice_is_refused(
    read_only: PartnerApplication, scope: str
) -> None:
    _assert_refused(_request(read_only, scope=scope), 400, "invalid_scope")


@pytest.mark.parametrize(
    "scope", ["ratings:read ratings:read", "ratings:read profile:read ratings:read"]
)
def test_a_refresh_naming_a_scope_twice_is_refused(
    linking: PartnerApplication, scope: str
) -> None:
    raw = _issued_pair(linking, "ratings:read profile:read")
    old = RefreshToken.objects.get()

    response = _request(
        linking, grant_type="refresh_token", refresh_token=raw, scope=scope
    )

    assert response.status_code == 400
    assert response.json()["error"] == "invalid_scope"
    assert AccessToken.objects.count() == 1
    assert RefreshToken.objects.count() == 1
    old.refresh_from_db()
    assert old.revoked is None


def test_a_request_without_a_scope_is_refused(submitter: PartnerApplication) -> None:
    _assert_refused(_request(submitter), 400, "invalid_scope")


@pytest.mark.parametrize("scope", ["", " ", "  "])
def test_a_blank_scope_is_refused(submitter: PartnerApplication, scope: str) -> None:
    _assert_refused(_request(submitter, scope=scope), 400, "invalid_scope")


def test_an_approved_application_without_a_scope_set_gets_nothing() -> None:
    application = PartnerApplicationFactory.create(client_secret=SECRET)
    approve(application, scope_set=ScopeSet.NONE)

    _assert_refused(_request(application, scope="ratings:read"), 400, "invalid_scope")


# Approval.


@pytest.mark.parametrize("data", [{"scope": "ratings:read"}, {}])
def test_an_unapproved_application_gets_no_token(data: dict[str, str]) -> None:
    application = PartnerApplicationFactory.create(client_secret=SECRET)

    _assert_refused(_request(application, **data), 400, "unauthorized_client")


def test_a_wrong_secret_is_refused(submitter: PartnerApplication) -> None:
    wrong = "made-up-wrong-secret-value"

    response = _request(submitter, wrong, scope="ratings:read")

    _assert_refused(response, 401, "invalid_client", wrong)


def test_an_unknown_client_is_refused() -> None:
    response = Client().post(
        TOKEN_URL,
        {"grant_type": "client_credentials", "scope": "ratings:read"},
        headers={"Authorization": _basic("made-up-unknown-client")},
    )

    _assert_refused(response, 401, "invalid_client")


# Grant types.


@pytest.fixture
def account_password() -> tuple[str, str]:
    password = "made-up-account-password-9481"
    account = UserFactory.create()
    account.set_password(password)
    account.save()
    return account.email, password


@pytest.fixture
def no_password_check(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Record every Account password check django-oauth-toolkit asks for."""
    checked: list[str] = []

    def authenticate(*args: Any, **kwargs: Any) -> None:
        checked.append("authenticate")

    monkeypatch.setattr(oauth2_validators, "authenticate", authenticate)
    return checked


@pytest.mark.parametrize(
    ("data", "error"),
    [
        ({"grant_type": "authorization_code", "code": "made-up-code"}, None),
        ({"grant_type": "refresh_token", "refresh_token": "made-up-refresh"}, None),
        ({"grant_type": DEVICE_CODE, "device_code": "made-up-device-code"}, None),
        ({"grant_type": DEVICE_CODE}, None),
        ({"grant_type": "implicit"}, "unsupported_grant_type"),
        ({"grant_type": "made-up-grant"}, "unsupported_grant_type"),
    ],
)
@pytest.mark.parametrize(
    "grant_type",
    [
        PartnerApplication.GRANT_CLIENT_CREDENTIALS,
        PartnerApplication.GRANT_AUTHORIZATION_CODE,
        PartnerApplication.GRANT_PASSWORD,
        PartnerApplication.GRANT_DEVICE_CODE,
    ],
)
def test_other_grant_types_are_refused(
    data: dict[str, str], error: str | None, grant_type: str
) -> None:
    application = approved_application(
        client_secret=SECRET,
        authorization_grant_type=grant_type,
        redirect_uris="https://partner.example.org/callback",
    )

    response = _request(application, scope="ratings:read", **data)

    assert response.status_code == 400
    assert response.json()["error"] in (
        {error} if error else {"unauthorized_client", "invalid_grant"}
    )
    assert AccessToken.objects.count() == 0


@pytest.mark.parametrize(
    "grant_type",
    [PartnerApplication.GRANT_CLIENT_CREDENTIALS, PartnerApplication.GRANT_PASSWORD],
)
def test_the_password_grant_is_refused_without_checking_the_password(
    account_password: tuple[str, str],
    no_password_check: list[str],
    grant_type: str,
) -> None:
    email, password = account_password
    application = approved_application(
        client_secret=SECRET, authorization_grant_type=grant_type
    )

    response = _request(
        application,
        grant_type="password",
        username=email,
        password=password,
        scope="ratings:read",
    )

    _assert_refused(response, 400, "invalid_grant", password)
    assert no_password_check == []


def test_an_application_not_registered_for_client_credentials_is_refused() -> None:
    application = approved_application(
        client_secret=SECRET,
        authorization_grant_type=PartnerApplication.GRANT_AUTHORIZATION_CODE,
        redirect_uris="https://partner.example.org/callback",
    )

    _assert_refused(
        _request(application, scope="ratings:read"), 400, "unauthorized_client"
    )


# Refresh tokens: issued for a player only, to an application approved for
# Log in with OPEN (#75).


def _issued_pair(application: PartnerApplication, scope: str) -> str:
    """A stored access and refresh token pair; returns the raw refresh token.

    A refresh token always has an Account (#75's authorization code
    tokens), so the pair gets a made-up one.
    """
    account = UserFactory.create()
    access = AccessToken(
        application=application,
        user=account,
        scope=scope,
        expires=timezone.now() + timedelta(hours=1),
    )
    set_token_value(access, secrets.token_urlsafe(32))
    access.save()
    raw = secrets.token_urlsafe(32)
    refresh = RefreshToken(
        application=application,
        user=account,
        access_token=access,
        token_family=uuid.uuid4(),
    )
    set_token_value(refresh, raw)
    refresh.save()
    return raw


def _refresh(application: PartnerApplication, raw: str) -> "Response":
    return _request(application, grant_type="refresh_token", refresh_token=raw)


def test_a_refresh_token_is_refused_without_the_linking_approval(
    submitter: PartnerApplication,
) -> None:
    raw = _issued_pair(submitter, "ratings:read")

    response = _refresh(submitter, raw)

    assert response.status_code == 400
    assert response.json()["error"] == "unauthorized_client"
    assert AccessToken.objects.count() == 1


def test_a_reused_refresh_token_revokes_what_it_issued(
    linking: PartnerApplication,
) -> None:
    raw = _issued_pair(linking, "ratings:read")
    first = _refresh(linking, raw)
    assert first.status_code == 200
    rotated = first.json()["access_token"]
    assert first.json()["refresh_token"] != raw

    again = _refresh(linking, raw)

    assert again.status_code == 400
    assert again.json()["error"] == "invalid_grant"
    checksum = hashlib.sha256(rotated.encode()).hexdigest()
    assert not AccessToken.objects.filter(token_checksum=checksum).exists()
    assert not RefreshToken.objects.filter(revoked__isnull=True).exists()


def test_an_issued_refresh_token_is_stored_hashed(
    linking: PartnerApplication,
) -> None:
    old = _issued_pair(linking, "ratings:read")
    before = set(RefreshToken.objects.values_list("pk", flat=True))

    response = _refresh(linking, old)

    assert response.status_code == 200
    raw = response.json()["refresh_token"]
    issued = RefreshToken.objects.exclude(pk__in=before).get()
    assert issued.token == ""
    assert issued.token_checksum == hashlib.sha256(raw.encode()).hexdigest()
    for row in RefreshToken.objects.values():
        assert all(raw not in str(value) for value in row.values())


def test_a_refresh_keeps_only_the_scopes_the_application_still_holds(
    linking: PartnerApplication,
) -> None:
    # A player's token holds the linking scopes only, whatever the Scope Set.
    raw = _issued_pair(linking, "matches:write ratings:read")

    response = _refresh(linking, raw)

    assert response.status_code == 200
    assert response.json()["scope"] == "ratings:read"
    newest = AccessToken.objects.order_by("-pk").first()
    assert newest is not None
    assert newest.scope == "ratings:read"


def test_a_refresh_is_refused_when_the_application_holds_none_of_its_scopes(
    linking: PartnerApplication,
) -> None:
    raw = _issued_pair(linking, "matches:write matches:read")
    old = RefreshToken.objects.get()

    response = _refresh(linking, raw)

    assert response.status_code == 400
    assert response.json()["error"] == "invalid_scope"
    assert "access_token" not in response.json()
    assert AccessToken.objects.count() == 1
    assert RefreshToken.objects.count() == 1
    old.refresh_from_db()
    assert old.revoked is None


def test_a_refresh_cannot_ask_for_a_scope_the_application_lost(
    linking: PartnerApplication,
) -> None:
    raw = _issued_pair(linking, "matches:write ratings:read")

    response = _request(
        linking,
        grant_type="refresh_token",
        refresh_token=raw,
        scope="matches:write",
    )

    assert response.status_code == 400
    assert response.json()["error"] == "invalid_scope"
    assert AccessToken.objects.count() == 1


def test_a_device_code_request_authenticates_the_client_first(
    submitter: PartnerApplication,
) -> None:
    wrong = "made-up-wrong-secret-value"

    response = _request(
        submitter, wrong, grant_type=DEVICE_CODE, device_code="made-up-device-code"
    )

    _assert_refused(response, 401, "invalid_client", wrong)


# The views.


@pytest.mark.parametrize("path", [TOKEN_URL, "/oauth/revoke_token/"])
def test_the_endpoints_need_no_csrf_token(
    submitter: PartnerApplication, path: str
) -> None:
    response = Client(enforce_csrf_checks=True).post(
        path,
        {"grant_type": "client_credentials", "scope": "ratings:read", "token": "x"},
        headers={"Authorization": _basic(submitter.client_id)},
    )

    assert response.status_code == 200


@pytest.mark.parametrize("view", [TokenView, RevokeTokenView])
def test_the_views_need_no_signed_in_account(view: type[View]) -> None:
    assert getattr(view.as_view(), "login_required", True) is False


@pytest.mark.parametrize("path", [TOKEN_URL, "/oauth/revoke_token/"])
def test_the_endpoints_answer_under_login_required_middleware(
    submitter: PartnerApplication, path: str, settings: Any
) -> None:
    middleware = [
        *settings.MIDDLEWARE,
        "django.contrib.auth.middleware.LoginRequiredMiddleware",
    ]
    with override_settings(MIDDLEWARE=middleware):
        response = Client().post(
            path,
            {"grant_type": "client_credentials", "scope": "ratings:read", "token": "x"},
            headers={"Authorization": _basic(submitter.client_id)},
        )

    assert response.status_code == 200
