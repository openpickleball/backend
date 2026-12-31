"""The partner error code registry covers every code a partner can get (#520).

Each test fails when code that can answer a partner gains an error code
with no entry in ``config/error_codes.py``, or when a 409 entry names a
code no partner operation documents. The field code scan reads literals
and module-level string constants only: a code built at run time is not
seen, so register a new one by hand too.
"""

import ast
import inspect
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from django.conf import settings
from ninja.operation import Operation
from oauthlib.oauth2.rfc6749 import errors as oauth_errors  # type: ignore[import-untyped]

from apps.matches.services import DuplicateKind
from apps.openapi.schema import render_schema
from apps.partners import oauth as partner_oauth
from apps.partners.auth import PartnerAuth
from config.api import api
from config.api_errors import _STATUS_CODES
from config.conflicts import ERROR_CODES_KEY
from config.error_codes import (
    API_ERROR_CODES,
    FIELD_CODE_MODULES,
    FIELD_ERROR_CODES,
    NOT_PARTNER_CODES,
    NOT_PARTNER_FIELD_CODES,
    RETRY_TEXT,
    TOKEN_ERROR_CODES,
    ErrorCode,
    Retry,
    render_error_codes,
)

BASE_DIR = Path(settings.BASE_DIR)
API_CODES = {entry.code for entry in API_ERROR_CODES}
FIELD_CODES = {entry.code for entry in FIELD_ERROR_CODES}
TOKEN_CODES = {entry.code for entry in TOKEN_ERROR_CODES}
# Statuses a partner operation answers that the document does not list:
# the body limit's 413 (every path, ADR 0040) and PartnerAuth's 400 for
# a query string it cannot parse.
UNDECLARED_STATUSES = {400, 413}
# RFC 6749, section 5.2: every error a token endpoint may answer.
RFC_6749_TOKEN_ERRORS = {
    "invalid_request",
    "invalid_client",
    "invalid_grant",
    "unauthorized_client",
    "unsupported_grant_type",
    "invalid_scope",
}


def test_insufficient_scope_says_how_a_player_allows_a_new_scope() -> None:
    (entry,) = [e for e in API_ERROR_CODES if e.code == "insufficient_scope"]

    assert "Log in with OPEN" in entry.action


def test_invalid_grant_tells_the_loser_of_an_overlapping_refresh_what_to_do() -> None:
    # The loser of two overlapping refreshes (#676) is still linked: the
    # winner's new refresh token is live, so starting over is wrong.
    (entry,) = [e for e in TOKEN_ERROR_CODES if e.code == "invalid_grant"]

    assert "used by another request at the same moment" in entry.meaning
    assert "refresh token" in entry.action
    assert "stored" in entry.action
    assert "Log in with OPEN" in entry.action


def test_invalid_grant_names_a_fallback_when_the_stored_token_is_refused() -> None:
    # A refresh that read the token after the other one committed is a
    # replay: the family ended, so the stored token is refused too (#676).
    (entry,) = [e for e in TOKEN_ERROR_CODES if e.code == "invalid_grant"]

    assert "refused too" in entry.action
    assert "active, or used" not in entry.meaning


@pytest.mark.parametrize("table", [API_ERROR_CODES, TOKEN_ERROR_CODES])
def test_an_outage_says_to_wait_and_how_not_to_submit_twice(
    table: tuple[ErrorCode, ...],
) -> None:
    (entry,) = [e for e in table if e.code == "unavailable"]

    assert (entry.status, entry.retry) == (503, Retry.AFTER_WAIT)
    assert "Retry-After" in entry.action
    # The page is public: it never says what OPEN runs on (ADR 0112).
    text = f"{entry.meaning} {entry.action}".lower()
    assert not any(word in text for word in ("valkey", "redis", "cache"))


def test_a_match_sent_again_after_an_outage_keeps_its_external_id() -> None:
    (entry,) = [e for e in API_ERROR_CODES if e.code == "unavailable"]

    assert "same `external_id`" in entry.action


def _operations() -> list[Operation]:
    return [
        operation
        for bound_router in api._get_bound_routers()
        for path_view in bound_router.path_operations.values()
        for operation in path_view.operations
    ]


def _partner_operations() -> list[Operation]:
    return [
        operation
        for operation in _operations()
        if any(isinstance(auth, PartnerAuth) for auth in operation.auth_callbacks)
    ]


def _partner_documented_operations() -> Iterator[dict[str, Any]]:
    """Every operation in the document whose security is PartnerAuth."""
    document = json.loads(render_schema())
    for methods in document["paths"].values():
        for operation in methods.values():
            schemes = {
                name
                for requirement in operation.get("security", [])
                for name in requirement
            }
            if "PartnerAuth" in schemes:
                yield operation


def _first_party_modules() -> Iterator[Path]:
    for root in ("apps", "config"):
        for path in sorted((BASE_DIR / root).rglob("*.py")):
            parts = path.relative_to(BASE_DIR).parts
            if "tests" in parts or "migrations" in parts:
                continue
            yield path


def _literal(node: ast.AST | None) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _call_name(node: ast.Call) -> str | None:
    func = node.func
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return None


def _response_codes(tree: ast.AST) -> set[str]:
    """Literal codes of ``ErrorResponse(code=...)`` and of dict bodies
    shaped like one (``code``, ``message``, and ``errors`` keys)."""
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and _call_name(node) == "ErrorResponse":
            for keyword in node.keywords:
                if keyword.arg == "code" and (literal := _literal(keyword.value)):
                    found.add(literal)
        if isinstance(node, ast.Dict):
            keys = {_literal(key) for key in node.keys}
            if {"code", "message", "errors"} <= keys:
                for key, item in zip(node.keys, node.values, strict=True):
                    if _literal(key) == "code" and (code := _literal(item)):
                        found.add(code)
    return found


def _constants(tree: ast.Module) -> dict[str, str]:
    """The module's top-level ``NAME = "text"`` constants."""
    found: dict[str, str] = {}
    for node in tree.body:
        value = node.value if isinstance(node, ast.Assign | ast.AnnAssign) else None
        targets = (
            node.targets
            if isinstance(node, ast.Assign)
            else [node.target]
            if isinstance(node, ast.AnnAssign)
            else []
        )
        if (text := _literal(value)) is not None:
            for target in targets:
                if isinstance(target, ast.Name):
                    found[target.id] = text
    return found


def _field_codes(tree: ast.Module) -> set[str]:
    """Field codes: ``MatchIssue``'s second argument,
    ``PydanticCustomError``'s and ``StartTimeError``'s first,
    ``_refused``'s second (each a literal or a module-level constant), the ``type`` of a dict error item with a
    ``loc``, a str assigned to ``code``, and the first item of a returned
    tuple that starts with a str (a ``(code, message)`` pair)."""
    positions = {
        "MatchIssue": 1,
        "PydanticCustomError": 0,
        "StartTimeError": 0,
        "_refused": 1,
    }
    constants = _constants(tree)

    def text(node: ast.AST) -> str | None:
        if isinstance(node, ast.Name):
            return constants.get(node.id)
        return _literal(node)

    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and (name := _call_name(node)) in positions:
            index = positions[name]
            if len(node.args) > index and (code := text(node.args[index])):
                found.add(code)
        if (
            isinstance(node, ast.Return)
            and isinstance(node.value, ast.Tuple)
            and node.value.elts
            and (code := text(node.value.elts[0]))
        ):
            found.add(code)
        if isinstance(node, ast.Dict):
            items = {
                _literal(key): value
                for key, value in zip(node.keys, node.values, strict=True)
            }
            if "loc" in items and (code := _literal(items.get("type"))):
                found.add(code)
        if (
            isinstance(node, ast.Assign)
            and any(
                isinstance(target, ast.Name) and target.id == "code"
                for target in node.targets
            )
            and (code := _literal(node.value))
        ):
            found.add(code)
    return found


def test_partner_operations_are_found() -> None:
    operations = _partner_operations()
    assert len(operations) >= 10
    assert len(list(_partner_documented_operations())) == len(operations)


def test_every_documented_partner_status_has_an_entry() -> None:
    declared = {
        int(status)
        for operation in _partner_documented_operations()
        for status in operation["responses"]
        if int(status) >= 400
    }
    registered = {entry.status for entry in API_ERROR_CODES}
    assert declared - registered == set()
    # No entry for a status no partner operation answers.
    assert registered - declared <= UNDECLARED_STATUSES


def test_partner_conflict_codes_match_the_document() -> None:
    documented = {
        code
        for operation in _partner_documented_operations()
        for code in operation["responses"].get("409", {}).get(ERROR_CODES_KEY, [])
    }
    registered = {entry.code for entry in API_ERROR_CODES if entry.status == 409}
    assert documented == registered


def test_every_error_response_code_is_registered_or_excluded() -> None:
    codes: set[str] = set(_STATUS_CODES.values())
    for path in _first_party_modules():
        codes |= _response_codes(ast.parse(path.read_text(encoding="utf-8")))
    # The scan is not vacuous: it finds the handlers' own codes.
    assert {"insufficient_scope", "throttled", "too_large"} <= codes
    known = API_CODES | TOKEN_CODES | set(NOT_PARTNER_CODES)
    assert codes - known == set()


def test_excluded_codes_are_not_registered() -> None:
    assert set(NOT_PARTNER_CODES).isdisjoint(API_CODES | TOKEN_CODES)
    assert set(NOT_PARTNER_FIELD_CODES).isdisjoint(FIELD_CODES)


def test_every_partner_view_module_is_scanned_for_field_codes() -> None:
    modules = {
        str(
            Path(inspect.getfile(inspect.unwrap(operation.view_func)))
            .resolve()
            .relative_to(BASE_DIR.resolve())
        )
        for operation in _partner_operations()
    }
    assert modules - set(FIELD_CODE_MODULES) == set()


@pytest.mark.parametrize("module", FIELD_CODE_MODULES)
def test_every_literal_field_code_is_registered_or_excluded(module: str) -> None:
    path = BASE_DIR / module
    codes = _field_codes(ast.parse(path.read_text(encoding="utf-8")))
    known = FIELD_CODES | set(NOT_PARTNER_FIELD_CODES)
    assert codes - known == set()


def test_field_code_scan_is_not_vacuous() -> None:
    found: set[str] = set()
    for module in FIELD_CODE_MODULES:
        found |= _field_codes(ast.parse((BASE_DIR / module).read_text("utf-8")))
    assert {
        "unknown_player",
        "match_count",
        "reason_required",
        "missing",
        "too_short",
        "utc_offset_required",
    } <= found


def test_every_duplicate_kind_is_registered() -> None:
    for kind in DuplicateKind:
        (entry,) = [e for e in FIELD_ERROR_CODES if e.code == kind.value]
        assert entry.status == 409


def test_token_errors_cover_the_rfc_and_opens_own_errors() -> None:
    assert RFC_6749_TOKEN_ERRORS <= TOKEN_CODES
    raised = {
        str(getattr(value, "error", ""))
        for value in vars(partner_oauth).values()
        if isinstance(value, type) and issubclass(value, oauth_errors.OAuth2Error)
    } - {""}
    assert raised
    assert raised <= TOKEN_CODES
    # The status each OAuth entry gives is oauthlib's own.
    by_error = {
        getattr(cls, "error", ""): getattr(cls, "status_code", None)
        for cls in vars(oauth_errors).values()
        if isinstance(cls, type) and issubclass(cls, oauth_errors.OAuth2Error)
    }
    for entry in TOKEN_ERROR_CODES:
        if entry.code in RFC_6749_TOKEN_ERRORS:
            assert entry.status == by_error[entry.code], entry.code


def test_codes_are_unique_within_each_table() -> None:
    for table in (API_ERROR_CODES, FIELD_ERROR_CODES, TOKEN_ERROR_CODES):
        codes = [entry.code for entry in table]
        assert len(codes) == len(set(codes))


def _entries() -> list[ErrorCode]:
    return [*API_ERROR_CODES, *FIELD_ERROR_CODES, *TOKEN_ERROR_CODES]


def test_every_entry_has_text_and_a_retry_rule() -> None:
    assert set(RETRY_TEXT) == set(Retry)
    for entry in _entries():
        assert entry.meaning.strip(), entry.code
        assert entry.action.strip(), entry.code
        assert entry.retry in RETRY_TEXT


def test_rendered_page_lists_every_code_once_per_table() -> None:
    text = render_error_codes()
    for entry in _entries():
        assert f"| `{entry.code}` |" in text
    # The stability rules are stated.
    assert "Codes are stable within `/api/v1/`." in text
    assert "Never parse it" in text
    assert "A message never repeats a value you sent." in text
    assert "\u2014" not in text


def test_rendering_refuses_a_pipe_in_an_entry(monkeypatch: pytest.MonkeyPatch) -> None:
    from config import error_codes

    bad = ErrorCode("x", 422, "a | b", Retry.NO, "c")
    monkeypatch.setattr(error_codes, "FIELD_ERROR_CODES", (bad,))
    with pytest.raises(ValueError, match="pipe"):
        error_codes.render_error_codes()


def test_rendering_is_stable() -> None:
    assert render_error_codes() == render_error_codes()
