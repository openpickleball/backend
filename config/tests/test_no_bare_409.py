"""No first-party module raises a bare 409 (#470, ADR 0102).

A 409 goes through ``config.conflicts.Conflict`` with a ``ConflictCode``,
so a new one cannot come back with the generic ``conflict`` code. This
reads every module under ``apps`` and ``config`` (tests aside) and
refuses ``HttpError(409, ...)``, ``HttpError(CONFLICT_STATUS, ...)``,
and the same with ``status_code=``.
"""

import ast
from pathlib import Path

from django.conf import settings

_CONFLICT_NAMES = {"CONFLICT_STATUS", "DUPLICATE_MATCH_STATUS"}


def _is_conflict_status(node: ast.expr) -> bool:
    if isinstance(node, ast.Constant):
        return node.value == 409
    if isinstance(node, ast.Name):
        return node.id in _CONFLICT_NAMES
    if isinstance(node, ast.Attribute):
        return node.attr in _CONFLICT_NAMES
    return False


def _is_http_error(func: ast.expr) -> bool:
    if isinstance(func, ast.Name):
        return func.id == "HttpError"
    if isinstance(func, ast.Attribute):
        return func.attr == "HttpError"
    return False


def bare_conflicts(source: str) -> list[int]:
    """The line of each ``HttpError`` call with a 409 status in ``source``."""
    lines = []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call) or not _is_http_error(node.func):
            continue
        status = node.args[0] if node.args else None
        for keyword in node.keywords:
            if keyword.arg == "status_code":
                status = keyword.value
        if status is not None and _is_conflict_status(status):
            lines.append(node.lineno)
    return lines


def _first_party_modules() -> list[Path]:
    root = Path(settings.BASE_DIR)
    return [
        path
        for folder in ("apps", "config")
        for path in sorted((root / folder).rglob("*.py"))
        if "tests" not in path.relative_to(root).parts
    ]


def test_the_check_finds_each_form_of_a_bare_409() -> None:
    source = (
        "from ninja.errors import HttpError\n"
        "from ninja import errors\n"
        "raise HttpError(409, 'a')\n"
        "raise HttpError(CONFLICT_STATUS, 'b')\n"
        "raise errors.HttpError(status_code=409, message='c')\n"
        "raise HttpError(api_errors.CONFLICT_STATUS, 'd')\n"
        "raise HttpError(404, 'not a conflict')\n"
        "raise Conflict(ConflictCode.CREATE_LIMIT, 'coded')\n"
    )

    assert bare_conflicts(source) == [3, 4, 5, 6]


def test_no_first_party_module_raises_a_bare_409() -> None:
    modules = _first_party_modules()
    found = {
        str(path): lines
        for path in modules
        if (lines := bare_conflicts(path.read_text(encoding="utf-8")))
    }

    assert len(modules) > 100
    assert found == {}
