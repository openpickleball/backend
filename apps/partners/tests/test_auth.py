"""PartnerAuth: OAuth2 bearer tokens with per-operation scopes (issue #27).

These tests mount placeholder operations, one per scope, on their own
API and URLconf. Requests go through Django's test client and the full
middleware. Tokens are made up.
"""

import base64
import secrets
import uuid
from datetime import timedelta
from typing import TYPE_CHECKING, Any

import pytest
from django.contrib.auth.models import AnonymousUser
from django.core.exceptions import ImproperlyConfigured
from django.http import HttpRequest
from django.test import Client
from django.urls import include, path
from django.utils import timezone
from oauth2_provider.models import get_access_token_model, set_token_value

from apps.accounts.tests.factories import UserFactory
from apps.partners.auth import PartnerAuth, partner_application
from apps.partners.models import PartnerApplication
from apps.partners.scopes import SCOPE_SETS, Scope, ScopeSet
from apps.partners.tests.factories import (
    PartnerApplicationFactory,
    approved_application,
    linking_application,
)
from config.api import OpenNinjaAPI
from config.auth import AGREEMENTS_REQUIRED_MESSAGE, account_auth

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse as Response

pytestmark = [pytest.mark.django_db, pytest.mark.urls(__name__)]

AccessToken = get_access_token_model()

_api = OpenNinjaAPI(urls_namespace=f"test-partner-auth-{uuid.uuid4().hex}")


def _seen(request: HttpRequest) -> dict[str, Any]:
    return {
        "client_id": partner_application(request).client_id,
        "token_pk": request.auth.pk,  # type: ignore[attr-defined]
        "anonymous": isinstance(request.user, AnonymousUser),
    }


# One placeholder operation per scope.
for _scope in Scope:
    _api.get(
        f"/{_scope.value.replace(':', '-')}",
        auth=PartnerAuth(scopes=[_scope]),
        operation_id=f"placeholder_{_scope.name.lower()}",
    )(_seen)


@_api.post(
    "/matches-write",
    auth=PartnerAuth(scopes=[Scope.MATCHES_WRITE]),
    operation_id="placeholder_post_matches_write",
)
def post_matches_write(request: HttpRequest) -> dict[str, Any]:
    return _seen(request)


@_api.get(
    "/read-and-write",
    auth=PartnerAuth(scopes=[Scope.MATCHES_READ, Scope.MATCHES_WRITE]),
    operation_id="placeholder_read_and_write",
)
def read_and_write(request: HttpRequest) -> dict[str, Any]:
    return _seen(request)


@_api.get(
    "/either",
    auth=[*account_auth, PartnerAuth(scopes=[Scope.RATINGS_READ])],
    operation_id="placeholder_either",
)
def either(request: HttpRequest) -> dict[str, str]:
    kind = "token" if isinstance(request.auth, AccessToken) else "account"  # type: ignore[attr-defined]
    return {"kind": kind}


@_api.get(
    "/async",
    auth=PartnerAuth(scopes=[Scope.RATINGS_READ]),
    operation_id="placeholder_async",
)
async def async_read(request: HttpRequest) -> dict[str, bool]:
    return {"ok": True}


# The project's URLs too, for the token endpoint and an Account operation.
urlpatterns = [path("partner-test/", _api.urls), path("", include("config.urls"))]

READ = "/partner-test/matches-read"
WRITE = "/partner-test/matches-write"
BOTH = "/partner-test/read-and-write"
EITHER = "/partner-test/either"
NO_CREDENTIALS = 'Bearer realm="OPEN"'
SECRET = "made-up-client-secret-for-tests-only"
INVALID_TOKEN = 'Bearer realm="OPEN", error="invalid_token"'


def _token(
    application: PartnerApplication | None,
    scope: str,
    *,
    expires_in: timedelta = timedelta(hours=1),
    user: Any = None,
) -> tuple[str, Any]:
    """A made-up access token stored as django-oauth-toolkit stores one."""
    raw = secrets.token_urlsafe(32)
    token = AccessToken(
        application=application,
        user=user,
        scope=scope,
        expires=timezone.now() + expires_in,
    )
    set_token_value(token, raw)
    token.save()
    return raw, token


def _get(url: str, raw: str | None = None, **headers: str) -> "Response":
    if raw is not None:
        headers["Authorization"] = f"Bearer {raw}"
    return Client().get(url, headers=headers)


def _assert_unauthorized(
    response: "Response", challenge: str, raw: str | None = None
) -> None:
    assert response.status_code == 401
    assert response.json() == {
        "code": "unauthorized",
        "message": "Authentication required.",
        "errors": [],
    }
    assert response["WWW-Authenticate"] == challenge
    if raw:
        _assert_not_echoed(response, raw)


def _assert_not_echoed(response: "Response", raw: str) -> None:
    assert raw not in response.content.decode()
    assert all(raw not in value for value in response.headers.values())


# Success.


@pytest.mark.parametrize("scope", sorted(SCOPE_SETS[ScopeSet.SUBMITTER]))
def test_a_token_with_the_scope_reaches_its_placeholder(scope: Scope) -> None:
    application = approved_application()
    raw, token = _token(application, scope.value)

    response = _get(f"/partner-test/{scope.value.replace(':', '-')}", raw)

    assert response.status_code == 200
    assert response.json() == {
        "client_id": application.client_id,
        "token_pk": token.pk,
        "anonymous": True,
    }


def test_the_bearer_scheme_is_case_insensitive() -> None:
    raw, _ = _token(approved_application(), "matches:read")

    response = _get(READ, Authorization=f"bearer {raw}")

    assert response.status_code == 200


def test_a_token_with_an_active_account_sets_request_user() -> None:
    account = UserFactory.create()
    # A token for a player holds the linking scopes only (#75).
    raw, _ = _token(linking_application(), "ratings:read", user=account)

    response = _get("/partner-test/ratings-read", raw)

    assert response.status_code == 200
    assert response.json()["anonymous"] is False


def test_every_declared_scope_is_needed() -> None:
    application = approved_application()
    both, _ = _token(application, "matches:read matches:write")
    one, _ = _token(application, "matches:read")

    assert _get(BOTH, both).status_code == 200
    response = _get(BOTH, one)

    assert response.status_code == 403
    assert response["WWW-Authenticate"] == (
        'Bearer realm="OPEN", error="insufficient_scope", '
        'scope="matches:read matches:write"'
    )


def test_an_async_operation_checks_the_token() -> None:
    application = approved_application()
    raw, _ = _token(application, "ratings:read")
    other, _ = _token(PartnerApplicationFactory.create(), "ratings:read")

    assert _get("/partner-test/async", raw).status_code == 200
    _assert_unauthorized(_get("/partner-test/async", other), INVALID_TOKEN, other)
    wrong, _ = _token(application, "matches:read")
    assert _get("/partner-test/async", wrong).status_code == 403


# No bearer token.


def test_no_token_is_401() -> None:
    _assert_unauthorized(_get(READ), NO_CREDENTIALS)


def test_another_scheme_is_401_without_an_error_code() -> None:
    basic = base64.b64encode(b"made-up:made-up").decode()

    _assert_unauthorized(_get(READ, Authorization=f"Basic {basic}"), NO_CREDENTIALS)


@pytest.mark.parametrize("header", ["   ", "\t"])
def test_a_blank_authorization_header_is_401(header: str) -> None:
    _assert_unauthorized(_get(READ, Authorization=header), NO_CREDENTIALS)


def test_a_tab_after_the_scheme_is_accepted() -> None:
    raw, _ = _token(approved_application(), "matches:read")

    assert _get(READ, Authorization=f"Bearer\t{raw}").status_code == 200


@pytest.mark.parametrize("header", ["Bearer", "Bearer ", "Bearer   "])
def test_a_bearer_header_without_a_token_is_an_invalid_token(header: str) -> None:
    _assert_unauthorized(_get(READ, Authorization=header), INVALID_TOKEN)


def test_a_token_in_the_query_string_is_refused() -> None:
    raw, _ = _token(approved_application(), "matches:read")

    _assert_unauthorized(_get(f"{READ}?access_token={raw}"), NO_CREDENTIALS, raw)


def test_a_token_in_the_query_string_is_refused_next_to_the_header() -> None:
    raw, _ = _token(approved_application(), "matches:read")

    response = _get(f"{READ}?access_token={raw}", raw)

    _assert_unauthorized(response, INVALID_TOKEN, raw)


def test_a_token_in_a_form_body_is_refused() -> None:
    raw, _ = _token(approved_application(), "matches:write")

    response = Client().post(WRITE, {"access_token": raw})

    _assert_unauthorized(response, NO_CREDENTIALS, raw)


def test_a_form_body_token_does_not_replace_a_bad_header() -> None:
    raw, _ = _token(approved_application(), "matches:write")

    response = Client().post(
        WRITE, {"access_token": raw}, headers={"Authorization": "Bearer made-up"}
    )

    _assert_unauthorized(response, INVALID_TOKEN, raw)


# Invalid tokens: one 401, whatever the reason.


def test_an_unknown_token_is_401() -> None:
    raw = secrets.token_urlsafe(32)

    _assert_unauthorized(_get(READ, raw), INVALID_TOKEN, raw)


def test_a_token_with_a_space_is_401() -> None:
    raw, _ = _token(approved_application(), "matches:read")

    response = _get(READ, Authorization=f"Bearer {raw} extra")

    _assert_unauthorized(response, INVALID_TOKEN, raw)


def test_an_expired_token_is_401() -> None:
    raw, _ = _token(
        approved_application(), "matches:read", expires_in=timedelta(seconds=-1)
    )

    _assert_unauthorized(_get(READ, raw), INVALID_TOKEN, raw)


def test_a_revoked_token_is_401() -> None:
    raw, token = _token(approved_application(), "matches:read")
    assert _get(READ, raw).status_code == 200

    token.revoke()

    _assert_unauthorized(_get(READ, raw), INVALID_TOKEN, raw)


def test_a_token_without_an_application_is_401() -> None:
    raw, _ = _token(None, "matches:read")

    _assert_unauthorized(_get(READ, raw), INVALID_TOKEN, raw)


def test_a_token_of_an_unapproved_application_is_401() -> None:
    raw, _ = _token(PartnerApplicationFactory.create(), "matches:read")

    _assert_unauthorized(_get(READ, raw), INVALID_TOKEN, raw)


def test_an_unapproved_application_is_refused_with_every_scope() -> None:
    every = " ".join(scope.value for scope in Scope)
    raw, _ = _token(PartnerApplicationFactory.create(), every)

    _assert_unauthorized(_get(BOTH, raw), INVALID_TOKEN, raw)
    response = Client().post(WRITE, headers={"Authorization": f"Bearer {raw}"})
    _assert_unauthorized(response, INVALID_TOKEN, raw)


def test_a_token_of_an_inactive_account_is_401() -> None:
    account = UserFactory.create(is_active=False)
    raw, _ = _token(approved_application(), "matches:read", user=account)

    _assert_unauthorized(_get(READ, raw), INVALID_TOKEN, raw)


# Scopes.


def test_a_token_without_matches_write_cannot_call_a_write_operation() -> None:
    raw, _ = _token(approved_application(), "matches:read ratings:read")

    response = Client().post(WRITE, headers={"Authorization": f"Bearer {raw}"})

    assert response.status_code == 403
    assert response.json() == {
        "code": "insufficient_scope",
        "message": "The access token does not have the scope this operation needs.",
        "errors": [],
    }
    assert response["WWW-Authenticate"] == (
        'Bearer realm="OPEN", error="insufficient_scope", scope="matches:write"'
    )
    _assert_not_echoed(response, raw)


@pytest.mark.parametrize(
    "scope",
    [
        "",
        "read write",
        "matches:writer",
        "matches",
        "MATCHES:WRITE",
        "matches:write,matches:read",
        "*",
    ],
)
def test_an_unknown_scope_grants_nothing(scope: str) -> None:
    raw, _ = _token(approved_application(), scope)

    response = Client().post(WRITE, headers={"Authorization": f"Bearer {raw}"})

    assert response.status_code == 403
    assert response.json()["code"] == "insufficient_scope"


def _issued(application: PartnerApplication, scope: str) -> str:
    """An access token from the token endpoint, by client credentials."""
    basic = base64.b64encode(f"{application.client_id}:{SECRET}".encode()).decode()
    issued = Client().post(
        "/oauth/token/",
        {"grant_type": "client_credentials", "scope": scope},
        headers={"Authorization": f"Basic {basic}"},
    )
    assert issued.status_code == 200, issued.content
    raw: str = issued.json()["access_token"]
    return raw


def test_a_token_from_the_token_endpoint_reaches_its_operation() -> None:
    """Issue #28's integration: client credentials, then a write operation."""
    application = approved_application(client_secret=SECRET)
    raw = _issued(application, "matches:write")

    response = Client().post(WRITE, headers={"Authorization": f"Bearer {raw}"})

    assert response.status_code == 200
    assert response.json()["client_id"] == application.client_id
    assert _get(READ, raw).status_code == 403


def test_a_token_from_the_token_endpoint_is_refused_once_expired() -> None:
    raw = _issued(approved_application(client_secret=SECRET), "matches:read")
    AccessToken.objects.update(expires=timezone.now() - timedelta(seconds=1))

    _assert_unauthorized(_get(READ, raw), INVALID_TOKEN, raw)


# The application's Scope Set, checked on every request (#28).


def _assert_insufficient_scope(response: "Response", scope: str) -> None:
    assert response.status_code == 403
    assert response.json()["code"] == "insufficient_scope"
    assert response["WWW-Authenticate"] == (
        f'Bearer realm="OPEN", error="insufficient_scope", scope="{scope}"'
    )


def test_a_token_scope_outside_the_scope_set_is_refused() -> None:
    raw, _ = _token(approved_application(scope_set=ScopeSet.READ_ONLY), "matches:write")

    response = Client().post(WRITE, headers={"Authorization": f"Bearer {raw}"})

    _assert_insufficient_scope(response, "matches:write")
    _assert_not_echoed(response, raw)


def test_a_token_scope_inside_the_scope_set_is_accepted() -> None:
    raw, _ = _token(approved_application(scope_set=ScopeSet.READ_ONLY), "ratings:read")

    assert _get("/partner-test/ratings-read", raw).status_code == 200


def test_an_approved_application_without_a_scope_set_reaches_nothing() -> None:
    raw, _ = _token(approved_application(scope_set=ScopeSet.NONE), "ratings:read")

    _assert_insufficient_scope(_get("/partner-test/ratings-read", raw), "ratings:read")


def test_a_narrowed_scope_set_takes_effect_on_issued_tokens() -> None:
    application = approved_application(client_secret=SECRET)
    raw = _issued(application, "matches:write ratings:read")
    assert (
        Client().post(WRITE, headers={"Authorization": f"Bearer {raw}"}).status_code
        == 200
    )

    application.scope_set = ScopeSet.READ_ONLY
    application.save(update_fields=["scope_set"])

    response = Client().post(WRITE, headers={"Authorization": f"Bearer {raw}"})
    _assert_insufficient_scope(response, "matches:write")
    assert _get("/partner-test/ratings-read", raw).status_code == 200


def test_every_declared_scope_must_be_in_the_scope_set() -> None:
    application = approved_application(scope_set=ScopeSet.READ_ONLY)
    raw, _ = _token(application, "matches:read matches:write")

    response = _get(BOTH, raw)

    _assert_insufficient_scope(response, "matches:read matches:write")


# Next to account_auth (#251).


def test_with_account_auth_a_token_is_accepted() -> None:
    raw, _ = _token(approved_application(), "ratings:read")

    response = _get(EITHER, raw)

    assert response.status_code == 200
    assert response.json() == {"kind": "token"}


def test_with_account_auth_a_session_is_accepted_without_a_challenge() -> None:
    client = Client()
    client.force_login(UserFactory.create())

    response = client.get(EITHER)

    assert response.status_code == 200
    assert response.json() == {"kind": "account"}
    assert "WWW-Authenticate" not in response


def test_with_account_auth_a_held_session_gets_agreements_required() -> None:
    """An Account that must accept new agreement versions is held on an
    operation that also takes a partner token (#237, ADR 0082)."""
    client = Client()
    client.force_login(UserFactory.create(agreements=False))

    response = client.get(EITHER)

    assert response.status_code == 403
    assert response.json() == {
        "code": "agreements_required",
        "message": AGREEMENTS_REQUIRED_MESSAGE,
        "errors": [],
    }


def test_with_account_auth_a_token_is_not_held_for_agreements() -> None:
    """A partner token is not an Account session, so the hold does not
    apply, even when the token names an Account that is held."""
    held = UserFactory.create(agreements=False)
    raw, _ = _token(linking_application(), "ratings:read", user=held)

    response = _get(EITHER, raw)

    assert response.status_code == 200
    assert response.json() == {"kind": "token"}


def test_with_account_auth_nothing_is_401_with_the_challenge() -> None:
    _assert_unauthorized(_get(EITHER), NO_CREDENTIALS)


def test_with_account_auth_an_invalid_token_is_401() -> None:
    raw, _ = _token(PartnerApplicationFactory.create(), "ratings:read")

    _assert_unauthorized(_get(EITHER, raw), INVALID_TOKEN, raw)


def test_without_partner_auth_a_401_has_no_bearer_challenge() -> None:
    response = Client().get("/api/v1/accounts/me")

    assert response.status_code == 401
    assert "WWW-Authenticate" not in response


# Declaring scopes.


def test_no_scope_is_refused() -> None:
    with pytest.raises(ImproperlyConfigured, match="at least one scope"):
        PartnerAuth(scopes=[])


@pytest.mark.parametrize("scope", ["matches:writer", "read", "", "Matches:Read"])
def test_an_unknown_scope_name_is_refused(scope: str) -> None:
    with pytest.raises(ImproperlyConfigured, match="is not an apps\\.partners"):
        PartnerAuth(scopes=[Scope.MATCHES_READ, scope])


def test_a_scope_name_string_is_accepted() -> None:
    auth = PartnerAuth(scopes=["matches:read", Scope.MATCHES_READ])

    assert auth.scopes == ["matches:read"]
    assert auth.declared_scopes == (Scope.MATCHES_READ,)


def test_a_malformed_query_string_is_400_not_500() -> None:
    raw, _ = _token(approved_application(), "matches:read")

    response = _get(f"{READ}?filter=%zz", raw)

    assert response.status_code == 400
    assert response.json() == {
        "code": "bad_request",
        "message": "The request is not valid.",
        "errors": [],
    }
    _assert_not_echoed(response, raw)
