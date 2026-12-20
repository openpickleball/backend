"""Every suppressed ruff security finding says why it is safe (#492).

Ruff's ``S`` rules run on all first-party code except migrations. A
finding that is not a problem is marked on its own line, as in
``# noqa: S608 - the table name comes from the model``, so a reader can
check the claim. These tests refuse a mark without a reason, a bare or
whole-file ``noqa``, joined codes, and ruff's own ``ignore``,
``file-ignore``, and ``disable`` comments for an ``S`` rule. They also pin
the ruff settings that choose the rules and the files.
"""

import io
import re
import subprocess
import tokenize
import tomllib
from pathlib import Path

import pytest

BASE_DIR = Path(__file__).resolve().parent.parent.parent
_NOQA = re.compile(r"\s*(?P<file>(?:ruff|flake8)\s*:\s*)?noqa\b(?P<rest>.*)", re.I)
_CODES = re.compile(
    r"\s*:\s*(?P<codes>[A-Z]+[0-9]+(?:[\s,]+[A-Z]+[0-9]+)*)(?P<reason>.*)", re.I
)
# Ruff's other suppression comments: ignore, file-ignore, and disable.
_RUFF_OTHER = re.compile(
    r"\s*ruff\s*:\s*(?:file-)?(?:ignore|disable)\s*\[(?P<codes>[^\]]*)\]?", re.I
)
_SECURITY_CODE = re.compile(r"\s*S\d*\s*", re.I)
_WORD = re.compile(r"[a-z]{2,}", re.I)

BARE = "names no rule, so it hides every finding"
WHOLE_FILE = "turns a security rule off for the whole file"
NO_REASON = "names a security rule without a reason"
JOINED = "joins rule codes with no space or comma"
NOT_NOQA = "hides a security rule: use noqa with a reason"


def _problem(comment: str) -> str | None:
    """Why this comment's suppression is refused, or None."""
    for part in comment.split("#"):
        if (other := _RUFF_OTHER.match(part)) is not None:
            if any(map(_SECURITY_CODE.fullmatch, other["codes"].split(","))):
                return NOT_NOQA
            continue
        if (noqa := _NOQA.match(part)) is None:
            continue
        if (found := _CODES.match(noqa["rest"])) is None:
            return BARE
        if found["reason"][:1].isalnum():
            return JOINED
        codes = re.split(r"[\s,]+", found["codes"])
        if not any(map(_SECURITY_CODE.fullmatch, codes)):
            continue
        if noqa["file"]:
            return WHOLE_FILE
        if _WORD.search(found["reason"]) is None:
            return NO_REASON
    return None


def _problems(source: str) -> list[tuple[int, str]]:
    """Each refused comment's line and problem. Only comments count, never
    the text of a string."""
    return [
        (token.start[0], problem)
        for token in tokenize.generate_tokens(io.StringIO(source).readline)
        if token.type == tokenize.COMMENT
        and (problem := _problem(token.string)) is not None
    ]


def _first_party_files() -> list[Path]:
    """Every tracked Python and stub file ruff checks: all but migrations."""
    listed = subprocess.run(
        ["git", "ls-files", "-z", "--", "*.py", "*.pyi"],
        cwd=BASE_DIR,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return [
        BASE_DIR / name
        for name in listed.split("\0")
        if name and "migrations" not in Path(name).parts
    ]


@pytest.mark.parametrize(
    "comment",
    [
        "# noqa: S608 - the table name comes from the model",
        "# noqa: S608, S611 - the table name comes from the model",
        "# noqa: PT011, S101 (checked above, see #492)",
        "# type: ignore[misc]  # noqa: S105 - a header name",
        # Not security rules.
        "# noqa: SIM102",
        "# noqa: E501,PT011",
        "# ruff: noqa: DJ008",
        "# ruff: ignore[SIM102]",
        # Not suppressions.
        "# The S608 rule needs a reason after noqa.",
        "# S608",
    ],
)
def test_allowed_comment(comment: str) -> None:
    assert _problem(comment) is None


@pytest.mark.parametrize(
    ("comment", "problem"),
    [
        ("# noqa", BARE),
        ("#NOQA", BARE),
        ("# noqa - all of it is fine", BARE),
        ("# noqa S608 - the colon is missing", BARE),
        ("# type: ignore[misc]  # noqa", BARE),
        ("# ruff: noqa", BARE),
        ("# flake8: noqa", BARE),
        ("# ruff: noqa: S608", WHOLE_FILE),
        ("# ruff: noqa: E501, S608 - every table name is a constant", WHOLE_FILE),
        ("# noqa: S608", NO_REASON),
        ("# NoQA:s608", NO_REASON),
        ("# noqa: S608 -", NO_REASON),
        ("# noqa: S608, E501", NO_REASON),
        ("# noqa: SIM102,S101", NO_REASON),
        ("# noqa: S608  # noqa: E501 - a long line", NO_REASON),
        ("# noqa: E501 - a long line  # noqa: S608", NO_REASON),
        ("# ruff: ignore[S608]", NOT_NOQA),
        ("# ruff: file-ignore[E501, S608]", NOT_NOQA),
        ("# ruff: disable[S]", NOT_NOQA),
    ],
)
def test_refused_comment(comment: str, problem: str) -> None:
    assert _problem(comment) == problem


def test_only_comments_count() -> None:
    source = 'text = "# noqa: S608"\nvalue = 1  # noqa: S105\n'
    assert _problems(source) == [(2, NO_REASON)]


def test_every_suppressed_security_finding_has_a_reason() -> None:
    files = _first_party_files()
    assert Path(__file__) in files
    assert any(path.suffix == ".pyi" for path in files)
    found = []
    for path in files:
        source = path.read_text(encoding="utf-8")
        # Reading a file's tokens is slow, and most have no suppression.
        if re.search(r"noqa|ruff\s*:", source, re.I) is None:
            continue
        found += [
            f"{path.relative_to(BASE_DIR)}:{line}: {problem}"
            for line, problem in _problems(source)
        ]
    assert found == []


def test_ruff_leaves_out_only_migrations_and_five_rules_in_tests() -> None:
    config = tomllib.loads((BASE_DIR / "pyproject.toml").read_text(encoding="utf-8"))
    ruff = config["tool"]["ruff"]
    assert ruff["extend-exclude"] == ["**/migrations/**", "*.md"]
    assert not {"exclude", "extend", "include"} & set(ruff)
    lint = ruff["lint"]
    assert not {"exclude", "extend-ignore", "extend-per-file-ignores"} & set(lint)
    assert "S" in lint["select"]
    assert [rule for rule in lint["ignore"] if _SECURITY_CODE.fullmatch(rule)] == []
    per_file = {
        pattern: sorted(rule for rule in rules if _SECURITY_CODE.fullmatch(rule))
        for pattern, rules in lint["per-file-ignores"].items()
    }
    assert {pattern: rules for pattern, rules in per_file.items() if rules} == {
        "**/tests/**": ["S101", "S105", "S106", "S603", "S607"]
    }


def test_no_other_file_configures_ruff() -> None:
    # Ruff reads the nearest of these files, which would replace the settings
    # in the root pyproject.toml for its directory.
    names = ("ruff.toml", ".ruff.toml", "pyproject.toml")
    listed = subprocess.run(
        ["git", "ls-files", "-z", "--", *(f":(glob)**/{name}" for name in names)],
        cwd=BASE_DIR,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    found = [name for name in listed.split("\0") if name]
    assert "pyproject.toml" in found
    others = [
        name
        for name in found
        if name != "pyproject.toml"
        and (
            Path(name).name != "pyproject.toml"
            or "ruff"
            in tomllib.loads((BASE_DIR / name).read_text(encoding="utf-8")).get(
                "tool", {}
            )
        )
    ]
    assert others == []
