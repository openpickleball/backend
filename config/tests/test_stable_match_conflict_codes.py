"""The two 409 codes that existed before ADR 0102 stay as they were.

A ``MatchStateError`` answers 409 ``conflict`` and a
``DuplicateMatchError`` 409 ``duplicate_match``, on the wire. Only the
match operations list ``conflict``, and only the match workflow names
``ConflictCode.CONFLICT`` in code.
"""

import json
import uuid
from pathlib import Path
from typing import Any

from django.conf import settings
from django.http import HttpRequest
from ninja.responses import NinjaJSONEncoder
from ninja.testing import TestClient

from apps.matches.services import DuplicateKind, DuplicateMatchError
from apps.matches.workflow import MatchStateError
from config.api import OpenNinjaAPI, api

MATCH_OPERATIONS = {
    "confirm_match",
    "correct_disputed_match",
    "correct_disputed_void",
    "correct_event_match",
    "correct_match",
    "create_match",
    "dispute_match",
    "dispute_match_void",
    "resolve_match_dispute",
    "resolve_void_dispute",
    "update_partner_match",
    "void_event_match",
    "void_partner_match",
    "void_results_file",
    "vouch_for_match",
    "vouch_for_partner_match",
    "withdraw_match_dispute",
    "withdraw_void_dispute",
}
# The only first-party modules that may name the code.
# config/error_codes.py documents the code for partners (#520); it raises nothing.
_USERS = {
    "config/conflicts.py",
    "config/error_codes.py",
    "apps/matches/api.py",
    "apps/matches/workflow.py",
}


def _raise(exc: Exception) -> dict[str, Any]:
    target = OpenNinjaAPI(urls_namespace=f"test-{uuid.uuid4().hex}")

    @target.post("/matches", operation_id="raise_match_conflict")
    def raise_match_conflict(request: HttpRequest) -> None:
        raise exc

    response = TestClient(target).post("/matches")
    assert response.status_code == 409
    body = response.json()
    assert isinstance(body, dict)
    return body


def test_a_match_state_error_answers_conflict() -> None:
    assert _raise(MatchStateError())["code"] == "conflict"


def test_a_duplicate_match_answers_duplicate_match() -> None:
    error = DuplicateMatchError(DuplicateKind.DUPLICATE_MATCH, None)

    assert _raise(error)["code"] == "duplicate_match"


def test_only_the_match_operations_list_conflict() -> None:
    document = json.loads(
        json.dumps(api.get_openapi_schema(path_prefix=""), cls=NinjaJSONEncoder)
    )
    listing = {
        operation["operationId"]
        for item in document["paths"].values()
        for operation in item.values()
        if "conflict" in operation["responses"].get("409", {}).get("x-error-codes", [])
    }

    assert listing == MATCH_OPERATIONS


def test_only_the_match_workflow_names_the_conflict_code() -> None:
    root = Path(settings.BASE_DIR)
    users = {
        str(path.relative_to(root))
        for folder in ("apps", "config")
        for path in (root / folder).rglob("*.py")
        if "tests" not in path.relative_to(root).parts
        and "ConflictCode.CONFLICT" in path.read_text(encoding="utf-8")
    }

    assert users <= _USERS
    assert "apps/matches/workflow.py" in users
