"""Pin the production app to one backend image digest, and follow its deploy.

The deploy workflow (`.github/workflows/deploy.yml`, #63) runs this with
the runner's own `python3`, before any uv sync, so it imports only the
standard library at module level and runs on Python 3.12. Maintainers
run it with:

    uv run python scripts/deploy_image.py pin --digest sha256:<64 hex> \\
        --output pinned.json .do/production.yaml

Three subcommands:

- `pin --digest D --output OUT SPEC`: reads an app spec (JSON, or YAML
  for a `.yaml` or `.yml` path, which needs PyYAML) and sets every
  service, worker, and job that runs the backend image on GHCR to digest
  D, dropping its tag and keeping its other image keys (such as
  `registry_credentials`). Static sites and other components stay as
  they are. Writes the spec as JSON to OUT and prints `changed` or
  `unchanged`, never the spec: a live spec holds encrypted secret values.
- `status --digest D --known BEFORE DEPLOYMENTS`: reads
  `doctl apps list-deployments -o json` output. BEFORE is the same output
  taken before the deploy (or a JSON list of deployment ids). Among the
  deployments not in BEFORE whose spec pins every backend component to D,
  it takes the newest (by `created_at` as a time; a missing or unreadable
  time counts as oldest) and prints its id and phase.
- `error OUTPUT`: reads what a failed `doctl ... -o json` wrote to
  stdout and prints each `errors[].detail` on its own line (#471), each
  made one line, and a detail holding an encrypted value (`EV[`)
  withheld. Anything else in the file is never printed: output that is
  not doctl's error shape (a successful update prints the live spec)
  prints only `doctl gave no error message`. It always exits 0; the
  workflow step decides the exit.

Exit codes: 0 for `pin` done, any `error`, or a deployment ACTIVE; 1
for a deployment that ended ERROR, CANCELED, or SUPERSEDED; 2 while the
deployment is pending or not there yet; 3 for bad input (an argument, a
file, or a spec; `error` reads a bad file as no message). Usage errors
exit 3 too, so a wait loop never reads them as pending. Messages name
files by path, but never echo a spec's contents, a malformed digest's
value, or any environment value.
"""

from __future__ import annotations

import argparse
import copy
import datetime as dt
import json
import re
import sys
from pathlib import Path
from typing import Any, NoReturn

# The image every backend component runs (.do/production.yaml).
BACKEND_IMAGE = {
    "registry_type": "GHCR",
    "registry": "openpickleball",
    "repository": "backend",
}
COMPONENT_KINDS = ("services", "workers", "jobs")
REQUIRED_COMPONENTS = ("web", "worker", "beat", "migrate")
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")

EXIT_ACTIVE = 0
EXIT_FAILED = 1
EXIT_PENDING = 2
EXIT_INPUT = 3
FAILED_PHASES = frozenset({"ERROR", "CANCELED", "SUPERSEDED"})
NO_ERROR_MESSAGE = "doctl gave no error message"
WITHHELD_MESSAGE = "an error message was withheld: it may hold an encrypted value"
# App Platform's mark on an encrypted value in a spec.
ENCRYPTED_MARK = "EV["


class DeployError(Exception):
    """The input cannot be used. The message never holds a value."""


def check_digest(digest: str) -> None:
    """Refuse anything but a sha256 image digest."""
    if not DIGEST.fullmatch(digest):
        raise DeployError(
            "--digest must be sha256: followed by 64 lowercase hex digits"
        )


def _is_backend(image: object) -> bool:
    return isinstance(image, dict) and all(
        image.get(key) == value for key, value in BACKEND_IMAGE.items()
    )


def _components(spec: dict[str, Any]) -> list[dict[str, Any]]:
    """Return the spec's services, workers, and jobs."""
    found: list[dict[str, Any]] = []
    for kind in COMPONENT_KINDS:
        items = spec.get(kind) or []
        if not isinstance(items, list):
            raise DeployError(f"the spec's {kind} is not a list")
        for item in items:
            if not isinstance(item, dict):
                raise DeployError(f"an entry in the spec's {kind} is not a mapping")
            found.append(item)
    return found


def pin_spec(spec: object, digest: str) -> tuple[dict[str, Any], bool]:
    """Return a copy of spec with every backend image pinned to digest.

    The second value says whether anything changed.
    """
    check_digest(digest)
    if not isinstance(spec, dict):
        raise DeployError("the spec is not a mapping")
    pinned = copy.deepcopy(spec)
    backend = [item for item in _components(pinned) if _is_backend(item.get("image"))]
    if not backend:
        raise DeployError("the spec has no component that runs the backend image")
    names = {item.get("name") for item in backend}
    missing = [name for name in REQUIRED_COMPONENTS if name not in names]
    if missing:
        raise DeployError(
            "the spec has no backend component named " + ", ".join(missing)
        )
    changed = False
    for item in backend:
        image = dict(item["image"])
        image.pop("tag", None)
        image["digest"] = digest
        if image != item["image"]:
            changed = True
        item["image"] = image
    return pinned, changed


def find_deployment(
    deployments: object, known: set[str], digest: str
) -> tuple[str, str] | None:
    """Return the id and phase of the newest new deployment of digest.

    A deployment counts when its id is not in known and its spec pins
    every backend component, at least one, to digest. Entries with
    missing keys are skipped, not refused.
    """
    newest: tuple[dt.datetime, str, str] | None = None
    for entry in deployments if isinstance(deployments, list) else []:
        if not isinstance(entry, dict):
            continue
        ident, phase, spec = entry.get("id"), entry.get("phase"), entry.get("spec")
        if not (
            isinstance(ident, str) and isinstance(phase, str) and isinstance(spec, dict)
        ):
            continue
        if ident in known:
            continue
        try:
            components = _components(spec)
        except DeployError:
            continue
        backend: list[dict[str, Any]] = [
            item["image"] for item in components if _is_backend(item.get("image"))
        ]
        if not backend or any(
            image.get("digest") != digest or "tag" in image for image in backend
        ):
            continue
        created = _created_at(entry.get("created_at"))
        if newest is None or created > newest[0]:
            newest = (created, ident, phase)
    return None if newest is None else (newest[1], newest[2])


# Sorts before any real time, so an undated deployment counts as oldest.
_OLDEST = dt.datetime.min.replace(tzinfo=dt.UTC)


def _created_at(value: object) -> dt.datetime:
    """Read a deployment's created_at as a time, or the oldest time."""
    if not isinstance(value, str):
        return _OLDEST
    try:
        created = dt.datetime.fromisoformat(value)
    except ValueError:
        return _OLDEST
    if created.tzinfo is None:
        created = created.replace(tzinfo=dt.UTC)
    return created


def exit_code(found: tuple[str, str] | None) -> int:
    """Map a deployment's phase to the status exit code."""
    if found is None:
        return EXIT_PENDING
    phase = found[1]
    if phase == "ACTIVE":
        return EXIT_ACTIVE
    if phase in FAILED_PHASES:
        return EXIT_FAILED
    return EXIT_PENDING


def known_ids(data: object) -> set[str]:
    """Read deployment ids from a list of ids or of deployments (or null)."""
    if data is None:
        return set()
    if not isinstance(data, list):
        raise DeployError("the known deployments file is not a list")
    ids: set[str] = set()
    for entry in data:
        if isinstance(entry, str):
            ids.add(entry)
        elif isinstance(entry, dict) and isinstance(entry.get("id"), str):
            ids.add(entry["id"])
    return ids


def _one_line(text: str) -> str:
    """Collapse every run of whitespace and unprintable characters to one space.

    So a detail can never start a new line, or a workflow command.
    """
    printable = "".join(ch if ch.isprintable() else " " for ch in text)
    return " ".join(printable.split())


def error_messages(data: object) -> list[str]:
    """Return the messages to print for doctl's error output.

    Only each `errors[].detail` string is used, made one line; a detail
    holding an encrypted value is replaced by a fixed message. With no
    usable detail, the one message is that doctl gave none.
    """
    messages: list[str] = []
    errors = data.get("errors") if isinstance(data, dict) else None
    for entry in errors if isinstance(errors, list) else []:
        detail = entry.get("detail") if isinstance(entry, dict) else None
        if not isinstance(detail, str):
            continue
        line = _one_line(detail)
        if not line:
            continue
        messages.append(WITHHELD_MESSAGE if ENCRYPTED_MARK in line else line)
    return messages or [NO_ERROR_MESSAGE]


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        raise DeployError(f"cannot read {path}") from None


def load_json(path: Path) -> object:
    """Read a JSON file. The error never quotes its content.

    JSON nested deeper than the recursion limit raises RecursionError,
    not ValueError, and counts as not valid too.
    """
    try:
        return json.loads(_read(path))
    except (ValueError, RecursionError):
        raise DeployError(f"{path} is not valid JSON") from None


def load_spec(path: Path) -> object:
    """Read an app spec: YAML for .yaml and .yml paths, JSON otherwise."""
    if path.suffix not in (".yaml", ".yml"):
        return load_json(path)
    # Only maintainers read YAML, with `uv run`; the workflow reads JSON.
    import yaml

    text = _read(path)
    try:
        return yaml.safe_load(text)
    except yaml.YAMLError:
        raise DeployError(f"{path} is not valid YAML") from None


class _Parser(argparse.ArgumentParser):
    """Exits 3 on a usage error, so it is never read as pending (2)."""

    def error(self, message: str) -> NoReturn:
        self.print_usage(sys.stderr)
        print(f"deploy_image: {message}", file=sys.stderr)
        sys.exit(EXIT_INPUT)


def _parser() -> argparse.ArgumentParser:
    parser = _Parser(
        prog="deploy_image.py",
        description="Pin the backend image digest; follow its deploy.",
    )
    commands = parser.add_subparsers(
        dest="command", required=True, parser_class=_Parser
    )
    pin = commands.add_parser("pin", help="pin a spec's backend image to a digest")
    pin.add_argument("--digest", required=True)
    pin.add_argument("--output", required=True, type=Path)
    pin.add_argument("spec", type=Path)
    status = commands.add_parser("status", help="report a deploy's phase")
    status.add_argument("--digest", required=True)
    status.add_argument("--known", required=True, type=Path)
    status.add_argument("deployments", type=Path)
    error = commands.add_parser("error", help="print a failed doctl call's error")
    error.add_argument("output", type=Path)
    return parser


def _pin(args: argparse.Namespace) -> int:
    check_digest(args.digest)
    pinned, changed = pin_spec(load_spec(args.spec), args.digest)
    try:
        args.output.write_text(json.dumps(pinned, indent=2) + "\n", encoding="utf-8")
    except OSError:
        raise DeployError(f"cannot write {args.output}") from None
    print("changed" if changed else "unchanged")
    return 0


def _status(args: argparse.Namespace) -> int:
    check_digest(args.digest)
    known = known_ids(load_json(args.known))
    found = find_deployment(load_json(args.deployments), known, args.digest)
    if found is None:
        print("no new deployment yet")
    else:
        print(f"{found[0]} {found[1]}")
    return exit_code(found)


def _error(args: argparse.Namespace) -> int:
    try:
        data = load_json(args.output)
    except DeployError:
        data = None
    for message in error_messages(data):
        print(message)
    return 0


def main(argv: list[str] | None = None) -> int:
    try:
        args = _parser().parse_args(argv)
    except SystemExit as stop:
        return stop.code if isinstance(stop.code, int) else EXIT_INPUT
    try:
        if args.command == "pin":
            return _pin(args)
        if args.command == "error":
            return _error(args)
        return _status(args)
    except DeployError as error:
        print(f"deploy_image: {error}", file=sys.stderr)
        return EXIT_INPUT


if __name__ == "__main__":
    sys.exit(main())
