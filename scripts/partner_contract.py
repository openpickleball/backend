"""Compare the partner contract with the last release's (ADR 0121, #521).

The partner contract is every operation whose `security` names the
`PartnerAuth` scheme: the operations under `/api/v1/partner/`, the rating
card addresses at `/api/v1/rating-cards` (ADR 0149), and the three Log in
with OPEN operations under `/api/v1/me` (ADR 0121, "Scope").
First-party operations are outside it, so this script cuts them out of
both OpenAPI documents before oasdiff compares them.

CI (`.github/workflows/api-contract.yml`) runs it with the runner's own
`python3`, with no uv sync. The release workflow
(`.github/workflows/release.yml`) runs it with `python3` too, after its
uv sync. So it imports only the standard library and runs on Python 3.12. oasdiff is installed by `scripts/install_oasdiff.sh`, pinned
and checksummed. Maintainers run it with:

    uv run python scripts/partner_contract.py check --oasdiff PATH

Subcommands:

- `base-tag [--before TAG]`: prints the newest release tag (`vX.Y.Z`,
  compared as numbers), or the newest one older than TAG. Exits 3 when
  there is none.
- `check [--base TAG] [--approved] [--oasdiff PATH]`: compares the
  partner contract in `openapi/openapi.json` with the one at TAG (the
  newest release tag when left out). oasdiff's errors and warnings both
  count as breaking, with the levels in `scripts/oasdiff-levels.txt`
  matched to ADR 0121: a new response enum value is not breaking, and a
  new response status is. A deprecated operation or field needs a sunset
  date (`x-sunset`) at least 180 days out. Exits 0 when nothing breaks, or
  when something breaks and `--approved` is given (the pull request
  carries the `breaking-change-approved` label); 1 on a breaking change
  without it.
- `changelog --output FILE [--tag TAG] [--oasdiff PATH]`: writes the
  partner contract's changelog, in Markdown, from the newest release
  older than TAG (the newest release when TAG is left out) to
  `openapi/openapi.json` as checked out.

Exit code 3 means bad input or a failure of git or oasdiff.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

SCHEME = "PartnerAuth"
DOCUMENT = "openapi/openapi.json"
LABEL = "breaking-change-approved"
LEVELS = Path(__file__).resolve().parent / "oasdiff-levels.txt"
# ADR 0121: a deprecated field or operation keeps working at least 6 months.
DEPRECATION_DAYS = "180"
# What oasdiff prints when it found nothing to list.
NOTHING = ("No changes", "No breaking changes", "Run 'oasdiff diff'")
TAG = re.compile(r"v(\d+)\.(\d+)\.(\d+)")
# The HTTP methods an OpenAPI path item may hold. Other keys (such as
# `parameters`) are not operations.
METHODS = {"get", "put", "post", "delete", "options", "head", "patch", "trace"}


class ContractError(Exception):
    """Bad input, or git or oasdiff failed. The message is safe to print."""


def is_partner_operation(operation: object) -> bool:
    """True when the operation accepts the PartnerAuth scheme."""
    if not isinstance(operation, dict):
        return False
    security = operation.get("security") or []
    return any(isinstance(entry, dict) and SCHEME in entry for entry in security)


def partner_document(document: dict[str, Any]) -> dict[str, Any]:
    """Return a copy of the document with only the partner operations.

    Components stay whole: oasdiff reports changes per operation, so a
    schema only first-party operations use never shows up.
    """
    paths: dict[str, Any] = {}
    for path, item in (document.get("paths") or {}).items():
        if not isinstance(item, dict):
            continue
        kept = {
            key: value
            for key, value in item.items()
            if key in METHODS and is_partner_operation(value)
        }
        if kept:
            shared = {key: value for key, value in item.items() if key not in METHODS}
            paths[path] = {**shared, **kept}
    return {**document, "paths": paths}


def _version(tag: str) -> tuple[int, int, int] | None:
    match = TAG.fullmatch(tag)
    if match is None:
        return None
    major, minor, patch = (int(part) for part in match.groups())
    return major, minor, patch


def newest_tag(tags: list[str], before: str | None = None) -> str | None:
    """The newest `vX.Y.Z` tag, or the newest one older than `before`."""
    limit = None
    if before is not None:
        limit = _version(before)
        if limit is None:
            raise ContractError(f"{before!r} is not a release tag (vX.Y.Z).")
    versions = [
        (version, tag)
        for tag in tags
        if (version := _version(tag)) is not None and (limit is None or version < limit)
    ]
    return max(versions)[1] if versions else None


def _git(*args: str) -> str:
    try:
        result = subprocess.run(  # noqa: S603 - fixed git commands, no shell
            ["git", *args],  # noqa: S607 - git from the PATH, as CI and a developer run it
            check=True,
            capture_output=True,
            text=True,
        )
    except (OSError, subprocess.CalledProcessError) as error:
        raise ContractError(f"git {args[0]} failed.") from error
    return result.stdout


def release_tags() -> list[str]:
    return _git("tag", "--list", "v*").split()


def _load(text: str, name: str) -> dict[str, Any]:
    try:
        document = json.loads(text)
    except json.JSONDecodeError as error:
        raise ContractError(f"{name} is not valid JSON.") from error
    if not isinstance(document, dict) or not isinstance(document.get("paths"), dict):
        raise ContractError(f"{name} is not an OpenAPI document.")
    return document


def _documents(base_tag: str, folder: Path) -> tuple[Path, Path]:
    """Write the partner contract at `base_tag` and as checked out."""
    base = _load(_git("show", f"{base_tag}:{DOCUMENT}"), f"{DOCUMENT} at {base_tag}")
    try:
        text = Path(DOCUMENT).read_text(encoding="utf-8")
    except OSError as error:
        raise ContractError(f"{DOCUMENT} could not be read.") from error
    revision = _load(text, DOCUMENT)
    # The release's own number moves with every release (#914). It is not a
    # change to the contract, so oasdiff never sees it.
    for document in (base, revision):
        if isinstance(document.get("info"), dict):
            document["info"]["version"] = "release"
    base_path = folder / "base.json"
    revision_path = folder / "revision.json"
    base_path.write_text(json.dumps(partner_document(base)), encoding="utf-8")
    revision_path.write_text(json.dumps(partner_document(revision)), encoding="utf-8")
    return base_path, revision_path


def _oasdiff(oasdiff: str, *args: str) -> subprocess.CompletedProcess[str]:
    # No external $ref is ever followed, and no config file is read.
    command = [
        oasdiff,
        *args,
        "--allow-external-refs=false",
        "--severity-levels",
        str(LEVELS),
    ]
    try:
        return subprocess.run(command, capture_output=True, text=True, check=False)  # noqa: S603 - an argument list, no shell
    except OSError as error:
        raise ContractError("oasdiff could not be run.") from error


def check(base_tag: str, approved: bool, oasdiff: str) -> int:
    with tempfile.TemporaryDirectory() as folder:
        base, revision = _documents(base_tag, Path(folder))
        result = _oasdiff(
            oasdiff,
            "breaking",
            str(base),
            str(revision),
            "--fail-on",
            "WARN",
            "--deprecation-days-stable",
            DEPRECATION_DAYS,
            "--format",
            "text",
            "--color",
            "never",
        )
    if result.returncode not in (0, 1):
        sys.stderr.write(result.stderr)
        raise ContractError(f"oasdiff failed with exit code {result.returncode}.")
    print(f"Partner contract compared with {base_tag}.")
    if result.stdout.strip():
        print(result.stdout.rstrip())
    if result.returncode == 0:
        print("No breaking change.")
        return 0
    if approved:
        print(
            f"Breaking change, approved by the {LABEL} label. "
            "Give it a changelog entry and, once the policy binds, "
            "the deprecation notice ADR 0121 requires."
        )
        return 0
    print(
        f"Breaking change in the partner contract. ADR 0121 decides what "
        f"may break and how partners are told. If a maintainer approves "
        f"it, add the {LABEL} label to the pull request."
    )
    return 1


def changelog(base_tag: str | None, tag: str | None, oasdiff: str) -> str:
    title = f"# Partner API changes in {tag}" if tag else "# Partner API changes"
    scope = (
        "Only the partner contract is listed: the operations that accept "
        "`PartnerAuth` (ADR 0121). First-party operations used by the "
        "OPEN app may change without notice."
    )
    if base_tag is None:
        return f"{title}\n\nThe first release. There is no earlier release to compare.\n\n{scope}\n"
    with tempfile.TemporaryDirectory() as folder:
        base, revision = _documents(base_tag, Path(folder))
        result = _oasdiff(
            oasdiff, "changelog", str(base), str(revision), "--format", "markdown"
        )
    if result.returncode != 0:
        sys.stderr.write(result.stderr)
        raise ContractError(f"oasdiff failed with exit code {result.returncode}.")
    # oasdiff's own title names `info.version`, which it is not given. The
    # title above names the tag instead.
    lines = [
        line
        for line in result.stdout.splitlines()
        if not line.startswith(("# API Changelog", *NOTHING))
    ]
    body = "\n".join(lines).strip() or "No change to the partner contract."
    return f"{title}\n\nCompared with {base_tag}. {scope}\n\n{body}\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    base_tag = commands.add_parser("base-tag")
    base_tag.add_argument("--before")
    check_parser = commands.add_parser("check")
    check_parser.add_argument("--base")
    check_parser.add_argument("--approved", action="store_true")
    check_parser.add_argument("--oasdiff", default="oasdiff")
    changelog_parser = commands.add_parser("changelog")
    changelog_parser.add_argument("--tag")
    changelog_parser.add_argument("--output", required=True, type=Path)
    changelog_parser.add_argument("--oasdiff", default="oasdiff")
    try:
        args = parser.parse_args(argv)
    except SystemExit as error:
        return 0 if error.code == 0 else 3
    try:
        if args.command == "base-tag":
            found = newest_tag(release_tags(), args.before)
            if found is None:
                raise ContractError("No earlier release tag.")
            print(found)
            return 0
        if args.command == "check":
            base = args.base or newest_tag(release_tags())
            if base is None:
                raise ContractError("No release tag to compare with.")
            return check(base, args.approved, args.oasdiff)
        if args.tag is not None and _version(args.tag) is None:
            raise ContractError(f"{args.tag!r} is not a release tag (vX.Y.Z).")
        base = newest_tag(release_tags(), args.tag)
        text = changelog(base, args.tag, args.oasdiff)
        args.output.write_text(text, encoding="utf-8")
        return 0
    except ContractError as error:
        print(f"error: {error}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main())
