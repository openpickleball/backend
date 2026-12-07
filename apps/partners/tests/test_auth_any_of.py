"""PartnerAuth with alternative scopes (#231, ADR 0118).

``PartnerAuth(any_of=[[a], [b]])`` accepts a token that holds every scope
of at least one alternative, with every other check unchanged. A token
with none gets the same 403 ``insufficient_scope``, naming every scope of
every alternative. The OpenAPI document lists one security requirement
per alternative. A test-only API; tokens are made up.
"""

import secrets
import uuid
from datetime import timedelta
from typing import TYPE_CHECKING, Any

import pytest
from django.core.exceptions import ImproperlyConfigured
from django.http import HttpRequest
from django.test import Client
from django.urls import path
from django.utils import timezone
from oauth2_provider.models import get_access_token_model, set_token_value

from apps.partners.auth import PartnerAuth, partner_application
from apps.partners.models import PartnerApplication
from apps.partners.scopes import Scope, ScopeSet
from apps.partners.tests.factories import (
    PartnerApplicationFactory,
    approved_application,
)
from config.api import OpenNinjaAPI

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse as Response

pytestmark = [pytest.mark.urls(__name__)]

AccessToken = get_access_token_model()

_api = OpenNinjaAPI(urls_namespace=f"test-partner-any-of-{uuid.uuid4().hex}")

EITHER_AUTH = PartnerAuth(any_of=[[Scope.MATCHES_WRITE], [Scope.MATCHES_READ]])


@_api.get("/either-scope", auth=EITHER_AUTH, operation_id="placeholder_any_of")
def either_scope(request: HttpRequest) -> dict[str, Any]:
    return {"client_id": partner_application(request).client_id}


urlpatterns = [path("partner-test/", _api.urls)]

URL = "/partner-test/either-scope"
INSUFFICIENT = (
    'Bearer realm="OPEN", error="insufficient_scope", '
    'scope="matches:write matches:read"'
)


def _token(application: PartnerApplication | None, scope: str) -> str:
    raw = secrets.token_urlsafe(32)
    token = AccessToken(
        application=application,
        scope=scope,
        expires=timezone.now() + timedelta(hours=1),
    )
    set_token_value(token, raw)
    token.save()
    return raw


def _get(raw: str | None) -> "Response":
    headers = {"Authorization": f"Bearer {raw}"} if raw is not None else {}
    return Client().get(URL, headers=headers)


@pytest.mark.django_db
@pytest.mark.parametrize(
    "scope", ["matches:write", "matches:read", "matches:read matches:write"]
)
def test_a_token_with_either_scope_passes(scope: str) -> None:
    application = approved_application()

    response = _get(_token(application, scope))

    assert response.status_code == 200
    assert response.json() == {"client_id": application.client_id}


@pytest.mark.django_db
@pytest.mark.parametrize("scope", ["ratings:read", "webhooks:manage", "profile:read"])
def test_a_token_with_neither_scope_is_403(scope: str) -> None:
    raw = _token(approved_application(), scope)

    response = _get(raw)

    assert response.status_code == 403
    assert response.json() == {
        "code": "insufficient_scope",
        "message": "The access token does not have the scope this operation needs.",
        "errors": [],
    }
    assert response["WWW-Authenticate"] == INSUFFICIENT
    assert raw not in response.content.decode()


@pytest.mark.django_db
def test_a_scope_the_scope_set_lost_does_not_count() -> None:
    # A read-only Scope Set holds neither matches scope.
    raw = _token(approved_application(ScopeSet.READ_ONLY), "matches:read")

    assert _get(raw).status_code == 403


@pytest.mark.django_db
def test_an_unapproved_application_is_401() -> None:
    raw = _token(PartnerApplicationFactory.create(), "matches:read")

    response = _get(raw)

    assert response.status_code == 401
    assert response["WWW-Authenticate"] == (
        'Bearer realm="OPEN", error="invalid_token"'
    )


@pytest.mark.django_db
def test_no_token_is_401() -> None:
    response = _get(None)

    assert response.status_code == 401
    assert response["WWW-Authenticate"] == 'Bearer realm="OPEN"'


def test_scopes_and_any_of_together_are_refused() -> None:
    with pytest.raises(ImproperlyConfigured):
        PartnerAuth(scopes=[Scope.MATCHES_READ], any_of=[[Scope.MATCHES_WRITE]])


@pytest.mark.parametrize("any_of", [[], [[]], [[Scope.MATCHES_READ], []]])
def test_an_empty_alternative_is_refused(any_of: list[list[Scope]]) -> None:
    with pytest.raises(ImproperlyConfigured, match="at least one scope"):
        PartnerAuth(any_of=any_of)


def test_an_unknown_scope_in_an_alternative_is_refused() -> None:
    with pytest.raises(ImproperlyConfigured, match="is not an apps\\.partners"):
        PartnerAuth(any_of=[[Scope.MATCHES_READ], ["matches:writer"]])


def test_the_document_lists_one_requirement_per_alternative() -> None:
    schema: dict[str, Any] = dict(_api.get_openapi_schema(path_prefix=""))
    operation = schema["paths"]["/either-scope"]["get"]

    assert operation["security"] == [
        {"PartnerAuth": ["matches:write"]},
        {"PartnerAuth": ["matches:read"]},
    ]
    assert "WWW-Authenticate" in operation["responses"][401]["headers"]
    assert operation["responses"][403]["description"].startswith(
        "Code `insufficient_scope`"
    )
