"""The OpenAPI document of partner operations (issue #27, ADR 0067).

A test-only API, so each case has an operation of its own shape. The
mounted partner match operations (#32) are tested in
``apps/matches/tests/test_partner_api.py``.
"""

import uuid
from typing import Any

import pytest
from django.core.exceptions import ImproperlyConfigured
from django.http import HttpRequest

from apps.partners.auth import PartnerAuth
from apps.partners.scopes import Scope
from config.api import OpenNinjaAPI
from config.api_errors import ErrorResponse
from config.auth import account_auth


class SubclassAuth(PartnerAuth):
    """A subclass keeps its own scheme name and still lists its scopes."""


def _schema() -> dict[str, Any]:
    api = OpenNinjaAPI(urls_namespace=f"test-{uuid.uuid4().hex}")

    @api.post(
        "/write",
        auth=PartnerAuth(scopes=[Scope.MATCHES_READ, Scope.MATCHES_WRITE]),
        operation_id="partner_write",
    )
    def partner_write(request: HttpRequest) -> None: ...

    @api.get(
        "/either",
        auth=[*account_auth, PartnerAuth(scopes=[Scope.RATINGS_READ])],
        operation_id="partner_either",
    )
    def partner_either(request: HttpRequest) -> None: ...

    @api.get(
        "/own-403",
        auth=PartnerAuth(scopes=[Scope.MATCHES_READ]),
        response={200: None, 403: ErrorResponse},
        openapi_extra={
            "responses": {403: {"description": "Not this application's match"}}
        },
        operation_id="partner_own_403",
    )
    def partner_own_403(request: HttpRequest) -> None: ...

    @api.get(
        "/subclass",
        auth=SubclassAuth(scopes=[Scope.PROFILE_READ]),
        operation_id="partner_subclass",
    )
    def partner_subclass(request: HttpRequest) -> None: ...

    @api.get("/account", auth=account_auth, operation_id="account_only")
    def account_only(request: HttpRequest) -> None: ...

    schema: dict[str, Any] = dict(api.get_openapi_schema(path_prefix=""))
    return schema


def test_the_bearer_scheme_is_documented() -> None:
    scheme = _schema()["components"]["securitySchemes"]["PartnerAuth"]

    assert scheme["type"] == "http"
    assert scheme["scheme"] == "bearer"
    assert "/oauth/token/" in scheme["description"]


def test_the_security_requirement_lists_the_scopes() -> None:
    paths = _schema()["paths"]

    assert paths["/write"]["post"]["security"] == [
        {"PartnerAuth": ["matches:read", "matches:write"]}
    ]
    assert paths["/either"]["get"]["security"] == [
        {"SessionTokenAuth": []},
        {"SessionAuth": []},
        {"PartnerAuth": ["ratings:read"]},
    ]


def test_a_partner_operation_documents_its_challenge_and_scope_403() -> None:
    responses = _schema()["paths"]["/write"]["post"]["responses"]

    assert "WWW-Authenticate" in responses[401]["headers"]
    assert "WWW-Authenticate" in responses[403]["headers"]
    description = responses[403]["description"]
    assert description.startswith("Code `insufficient_scope`")
    assert "mfa_required" not in description


def test_a_mixed_operation_documents_both_403_codes() -> None:
    responses = _schema()["paths"]["/either"]["get"]["responses"]

    description = responses[403]["description"]
    assert "mfa_required" in description
    assert "insufficient_scope" in description
    assert "WWW-Authenticate" in responses[401]["headers"]


def test_an_account_operation_has_no_bearer_challenge() -> None:
    responses = _schema()["paths"]["/account"]["get"]["responses"]

    assert "headers" not in responses[401]
    assert "headers" not in responses[403]
    assert "insufficient_scope" not in responses[403]["description"]


def test_an_operation_403_keeps_its_own_description() -> None:
    responses = _schema()["paths"]["/own-403"]["get"]["responses"]

    description = responses[403]["description"]
    assert description.startswith("Not this application's match.")
    assert "insufficient_scope" in description
    assert "WWW-Authenticate" in responses[403]["headers"]


def test_a_subclass_lists_its_scopes_under_its_own_name() -> None:
    operation = _schema()["paths"]["/subclass"]["get"]

    assert operation["security"] == [{"SubclassAuth": ["profile:read"]}]
    assert "WWW-Authenticate" in operation["responses"][401]["headers"]


def test_a_partner_operation_may_not_set_its_own_security() -> None:
    api = OpenNinjaAPI(urls_namespace=f"test-{uuid.uuid4().hex}")

    @api.get(
        "/own-security",
        auth=PartnerAuth(scopes=[Scope.MATCHES_READ]),
        openapi_extra={"security": [{"Other": []}, {"PartnerAuth": []}]},
        operation_id="partner_own_security",
    )
    def partner_own_security(request: HttpRequest) -> None: ...

    with pytest.raises(ImproperlyConfigured, match="openapi_extra"):
        api.get_openapi_schema(path_prefix="")
