"""Stable codes for every 409 (#470, ADR 0102).

Every 409 under /api/v1/ carries a code from ``ConflictCode``, never the
generic ``conflict``, with its fixed message unchanged. Each operation
documents its 409's codes as ``x-error-codes``, and building the
document refuses a 409 without known codes, codes without a 409, and a
409 with another schema.
"""

import json
import uuid
from typing import Any

import pytest
from django.core.exceptions import ImproperlyConfigured
from django.http import HttpRequest
from ninja import Schema
from ninja.responses import NinjaJSONEncoder
from ninja.testing import TestClient

from config.api import OpenNinjaAPI, api
from config.api_errors import ErrorResponse
from config.conflicts import (
    CONFLICT_DESCRIPTIONS,
    Conflict,
    ConflictCode,
    conflict_responses,
)

ERROR_REF = {"$ref": "#/components/schemas/ErrorResponse"}


class _Other(Schema):
    detail: str


def _document(target: OpenNinjaAPI) -> dict[str, Any]:
    schema = target.get_openapi_schema(path_prefix="")
    document: dict[str, Any] = json.loads(json.dumps(schema, cls=NinjaJSONEncoder))
    return document


def _api() -> OpenNinjaAPI:
    return OpenNinjaAPI(urls_namespace=f"test-{uuid.uuid4().hex}")


def test_every_code_has_a_one_line_description() -> None:
    assert set(CONFLICT_DESCRIPTIONS) == set(ConflictCode)
    for code, description in CONFLICT_DESCRIPTIONS.items():
        assert description.strip() == description, code
        assert "\n" not in description, code
        assert description.endswith("."), code
    assert "conflict" not in {code.value for code in ConflictCode}


def test_a_conflict_answers_409_with_its_code_and_message() -> None:
    target = _api()

    @target.post(
        "/thing",
        response={204: None, 409: ErrorResponse},
        operation_id="make_thing",
        openapi_extra=conflict_responses(ConflictCode.CREATE_LIMIT),
    )
    def make_thing(request: HttpRequest) -> None:
        raise Conflict(ConflictCode.CREATE_LIMIT, "Made-up fixed text.")

    response = TestClient(target).post("/thing")

    assert response.status_code == 409
    assert response.json() == {
        "code": "create_limit",
        "message": "Made-up fixed text.",
        "errors": [],
    }


def test_the_409_documents_each_code_after_its_own_description() -> None:
    target = _api()

    @target.post(
        "/thing",
        response={204: None, 409: ErrorResponse},
        operation_id="make_thing",
        openapi_extra=conflict_responses(
            ConflictCode.CREATE_LIMIT, ConflictCode.NAME_LOCKED
        ),
    )
    def make_thing(request: HttpRequest) -> None:
        return None

    conflict = _document(target)["paths"]["/thing"]["post"]["responses"]["409"]

    assert conflict["x-error-codes"] == ["create_limit", "name_locked"]
    assert conflict["content"]["application/json"]["schema"] == ERROR_REF
    assert conflict["description"] == (
        "Conflict. "
        f"Code `create_limit`: {CONFLICT_DESCRIPTIONS[ConflictCode.CREATE_LIMIT]} "
        f"Code `name_locked`: {CONFLICT_DESCRIPTIONS[ConflictCode.NAME_LOCKED]}"
    )


def test_the_helper_merges_with_other_extras() -> None:
    extra = {"responses": {403: {"description": "Made-up 403."}}, "tags": ["x"]}

    merged = conflict_responses(ConflictCode.MATCH_STATUS, extra=extra)

    assert merged == {
        "responses": {
            403: {"description": "Made-up 403."},
            409: {"x-error-codes": ["match_status"]},
        },
        "tags": ["x"],
    }
    # The extra itself is left as it was.
    assert 409 not in extra["responses"]


def test_a_409_without_codes_refuses_to_build() -> None:
    target = _api()

    @target.post(
        "/thing",
        response={204: None, 409: ErrorResponse},
        operation_id="no_codes",
    )
    def no_codes(request: HttpRequest) -> None:
        return None

    with pytest.raises(ImproperlyConfigured, match="no_codes"):
        target.get_openapi_schema(path_prefix="")


def test_an_unknown_code_refuses_to_build() -> None:
    target = _api()

    @target.post(
        "/thing",
        response={204: None, 409: ErrorResponse},
        operation_id="unknown_code",
        openapi_extra={"responses": {409: {"x-error-codes": ["made_up"]}}},
    )
    def unknown_code(request: HttpRequest) -> None:
        return None

    with pytest.raises(ImproperlyConfigured, match="unknown_code"):
        target.get_openapi_schema(path_prefix="")


def test_an_empty_code_list_refuses_to_build() -> None:
    target = _api()

    @target.post(
        "/thing",
        response={204: None, 409: ErrorResponse},
        operation_id="empty_codes",
        openapi_extra={"responses": {409: {"x-error-codes": []}}},
    )
    def empty_codes(request: HttpRequest) -> None:
        return None

    with pytest.raises(ImproperlyConfigured, match="empty_codes"):
        target.get_openapi_schema(path_prefix="")


def test_codes_on_an_operation_without_a_409_refuse_to_build() -> None:
    target = _api()

    @target.post(
        "/thing",
        response={204: None},
        operation_id="codes_no_409",
        openapi_extra=conflict_responses(ConflictCode.CREATE_LIMIT),
    )
    def codes_no_409(request: HttpRequest) -> None:
        return None

    with pytest.raises(ImproperlyConfigured, match="codes_no_409"):
        target.get_openapi_schema(path_prefix="")


def test_codes_on_another_status_refuse_to_build() -> None:
    target = _api()

    @target.post(
        "/thing",
        response={204: None, 403: ErrorResponse},
        operation_id="codes_on_403",
        openapi_extra={"responses": {403: {"x-error-codes": ["create_limit"]}}},
    )
    def codes_on_403(request: HttpRequest) -> None:
        return None

    with pytest.raises(ImproperlyConfigured, match="codes_on_403"):
        target.get_openapi_schema(path_prefix="")


def test_a_409_with_another_schema_refuses_to_build() -> None:
    target = _api()

    @target.post(
        "/thing",
        response={204: None, 409: _Other},
        operation_id="other_schema",
        openapi_extra=conflict_responses(ConflictCode.CREATE_LIMIT),
    )
    def other_schema(request: HttpRequest) -> None:
        return None

    with pytest.raises(ImproperlyConfigured, match="other_schema"):
        target.get_openapi_schema(path_prefix="")


def test_every_409_in_the_document_has_known_codes() -> None:
    document = _document(api)
    known = {code.value for code in ConflictCode}
    seen = 0

    for item in document["paths"].values():
        for operation in item.values():
            conflict = operation.get("responses", {}).get("409")
            if conflict is None:
                continue
            seen += 1
            codes = conflict.get("x-error-codes")
            assert codes, operation["operationId"]
            assert set(codes) <= known, operation["operationId"]

    assert seen > 30


@pytest.mark.parametrize("extra", [None, conflict_responses(ConflictCode.CREATE_LIMIT)])
def test_a_409_with_no_schema_says_so(extra: dict[str, Any] | None) -> None:
    target = _api()

    @target.post(
        "/thing",
        response={204: None, 409: None},
        operation_id="none_409",
        openapi_extra=extra,
    )
    def none_409(request: HttpRequest) -> None:
        return None

    with pytest.raises(ImproperlyConfigured) as raised:
        target.get_openapi_schema(path_prefix="")

    assert "none_409" in str(raised.value)
    assert "returns ErrorResponse" in str(raised.value)
    assert "declares no 409" not in str(raised.value)
