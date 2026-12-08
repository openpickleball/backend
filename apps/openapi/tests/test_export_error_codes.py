"""The committed partner error code reference and its command (#520)."""

from io import StringIO
from pathlib import Path

import pytest
from django.core.management import CommandError, call_command, get_commands
from pytest_django.fixtures import Settings

from config import error_codes
from config.error_codes import ErrorCode, Retry, error_codes_path, render_error_codes

COMMAND = "export_error_codes"
REGENERATE = "uv run python manage.py export_error_codes"


def _export(*args: str) -> str:
    out = StringIO()
    call_command(COMMAND, *args, stdout=out)
    return out.getvalue()


def test_command_is_opens() -> None:
    assert get_commands()[COMMAND] == "apps.openapi"


def test_committed_reference_is_current() -> None:
    _export("--check")


def test_writes_reference(tmp_path: Path) -> None:
    output = tmp_path / "error-codes.md"

    message = _export("--output", str(output))

    text = output.read_text(encoding="utf-8")
    assert text == render_error_codes()
    assert text.endswith("\n")
    assert not text.endswith("\n\n")
    assert b"\r\n" not in output.read_bytes()
    assert str(output) in message


def test_default_output_is_repository_file(
    tmp_path: Path, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings.BASE_DIR = tmp_path / "repo"
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)

    _export()

    written = tmp_path / "repo" / "docs" / "partners" / "error-codes.md"
    assert error_codes_path() == written
    assert written.read_text(encoding="utf-8") == render_error_codes()
    assert not (elsewhere / "docs").exists()


def test_check_fails_on_drift(tmp_path: Path) -> None:
    output = tmp_path / "error-codes.md"
    stale = render_error_codes().replace("# Error codes", "# Old codes")
    output.write_text(stale, encoding="utf-8", newline="\n")

    with pytest.raises(CommandError) as raised:
        _export("--output", str(output), "--check")

    assert "out of date" in str(raised.value)
    assert REGENERATE in str(raised.value)
    assert output.read_text(encoding="utf-8") == stale


def test_check_fails_when_missing(tmp_path: Path) -> None:
    output = tmp_path / "error-codes.md"

    with pytest.raises(CommandError) as raised:
        _export("--output", str(output), "--check")

    assert "missing" in str(raised.value)
    assert REGENERATE in str(raised.value)
    assert not output.exists()


def test_check_fails_on_crlf_line_endings(tmp_path: Path) -> None:
    output = tmp_path / "error-codes.md"
    output.write_text(render_error_codes(), encoding="utf-8", newline="\r\n")

    with pytest.raises(CommandError, match="out of date"):
        _export("--output", str(output), "--check")


def test_check_fails_when_a_code_is_added(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    output = tmp_path / "error-codes.md"
    _export("--output", str(output))
    added = ErrorCode("new_code", 422, "A new code.", Retry.AFTER_FIX, "Fix it.")
    monkeypatch.setattr(
        error_codes, "FIELD_ERROR_CODES", (*error_codes.FIELD_ERROR_CODES, added)
    )

    with pytest.raises(CommandError, match="out of date"):
        _export("--output", str(output), "--check")
