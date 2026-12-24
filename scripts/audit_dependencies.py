"""Audit the locked dependencies for known vulnerabilities.

CI runs this on every pull request, every push to main, and weekly
(`.github/workflows/audit.yml`). Run it locally with:

    uv run python scripts/audit_dependencies.py

It checks three things and exits non-zero when any fails:

1. Every accepted exception in `.github/pip-audit-exceptions.toml` has an
   id, a package, a reason, and an expiry date that has not passed.
2. `uv.lock` installs every package from PyPI, the engine included
   (ADR 0095): each comes from the PyPI index, each of its files from
   PyPI's file host, and the engine is there.
3. pip-audit reports on every package in `uv.lock` except the project,
   whatever its group, platform, or Python version, and finds no known
   vulnerability apart from the accepted exceptions. An exception covers
   its advisory in its own package only.

The script reads `uv.lock` itself. A file from `uv export` keeps
environment markers, and pip-audit skips a line whose marker does not match
the machine it runs on, so a Windows-only package would go unchecked (#800).
It does not check that `uv.lock` is in step with `pyproject.toml`:
`uv sync --locked` does, and the workflow runs it first.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import subprocess
import sys
import tempfile
import tomllib
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
EXCEPTIONS_FILE = BASE_DIR / ".github" / "pip-audit-exceptions.toml"
LOCK_FILE = BASE_DIR / "uv.lock"

ENGINE_PACKAGE = "openpickleball-engine"
PYPI = "https://pypi.org/simple"
# Where PyPI serves every file it lists.
PYPI_FILES = "https://files.pythonhosted.org/packages/"
NAME = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?")
VERSION = re.compile(r"[A-Za-z0-9][A-Za-z0-9.!+_-]*")
# An advisory id has no spaces, such as GHSA-xxxx-xxxx-xxxx or PYSEC-2024-1.
ADVISORY_ID = re.compile(r"[A-Z][A-Z0-9]*-[A-Za-z0-9-]+")


class AuditConfigError(Exception):
    """The audit could not be done, or a file breaks its rules."""


@dataclass(frozen=True)
class AcceptedException:
    """A known vulnerability the project accepts until its expiry date."""

    id: str
    package: str
    reason: str
    expires: dt.date


def normalize(name: str) -> str:
    """Return a package name in its normalized form (PEP 503)."""
    return re.sub(r"[-_.]+", "-", name).lower()


def _text(entry: dict[str, object], key: str, where: str) -> str:
    value = entry.get(key)
    if not isinstance(value, str) or not value.strip():
        raise AuditConfigError(f"{where}: {key} must be a non-empty string")
    return value.strip()


def load_exceptions(text: str, today: dt.date) -> list[AcceptedException]:
    """Parse the exceptions file, refusing malformed and expired entries."""
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        raise AuditConfigError(f"exceptions file is not valid TOML: {error}") from None
    unknown = set(data) - {"exception"}
    if unknown:
        raise AuditConfigError(
            f"exceptions file has unknown keys: {', '.join(sorted(unknown))}"
        )
    entries = data.get("exception", [])
    if not isinstance(entries, list):
        raise AuditConfigError("exception must be an array of tables ([[exception]])")
    accepted: list[AcceptedException] = []
    seen: set[tuple[str, str]] = set()
    for number, entry in enumerate(entries, start=1):
        where = f"exception {number}"
        if not isinstance(entry, dict):
            raise AuditConfigError(f"{where}: must be a table")
        unknown = set(entry) - {"id", "package", "reason", "expires"}
        if unknown:
            raise AuditConfigError(
                f"{where}: unknown keys: {', '.join(sorted(unknown))}"
            )
        advisory = _text(entry, "id", where)
        if not ADVISORY_ID.fullmatch(advisory):
            raise AuditConfigError(f"{where}: id {advisory!r} is not an advisory id")
        where = f"exception {advisory}"
        package = _text(entry, "package", where)
        # One advisory can cover several packages, each with its own entry.
        if (normalize(package), advisory) in seen:
            raise AuditConfigError(f"{where}: listed more than once for {package}")
        seen.add((normalize(package), advisory))
        reason = _text(entry, "reason", where)
        expires = entry.get("expires")
        # A TOML datetime is a datetime, a subclass of date: refuse it too.
        if not isinstance(expires, dt.date) or isinstance(expires, dt.datetime):
            raise AuditConfigError(
                f"{where}: expires must be a date, such as 2027-01-31"
            )
        if expires < today:
            raise AuditConfigError(
                f"{where}: expired on {expires.isoformat()}; fix the "
                "vulnerability, or review the exception and set a new date"
            )
        accepted.append(AcceptedException(advisory, package, reason, expires))
    return accepted


def check_lock_sources(text: str) -> None:
    """Refuse any package in uv.lock that does not come from PyPI.

    A package must name the PyPI index as its source, and each of its
    files (sdist and wheels) must be served by PyPI's file host, since uv
    downloads from the file's own URL. The project itself (a virtual
    source) is the only exception. The engine must be there, from PyPI like
    every other package.
    """
    data = tomllib.loads(text)
    engine_found = False
    for package in data.get("package", []):
        name = package.get("name")
        source = package.get("source", {})
        if source == {"virtual": "."}:
            continue
        if name == ENGINE_PACKAGE:
            engine_found = True
        if source != {"registry": PYPI}:
            raise AuditConfigError(
                f"{name} is not installed from PyPI, so pip-audit cannot "
                "check it by its hashes"
            )
        files = [package.get("sdist"), *package.get("wheels", [])]
        for file in files:
            if file is None:
                continue
            url = file.get("url") if isinstance(file, dict) else None
            if not isinstance(url, str) or not url.startswith(PYPI_FILES):
                raise AuditConfigError(
                    f"{name} has a file that PyPI does not serve: every sdist "
                    f"and wheel URL must start with {PYPI_FILES}"
                )
    if not engine_found:
        raise AuditConfigError(f"{ENGINE_PACKAGE} is missing from uv.lock")


@dataclass(frozen=True)
class Pin:
    """One locked version of a package."""

    name: str
    version: str

    def __str__(self) -> str:
        return f"{self.name}=={self.version}"


def uv_lock_pins(text: str) -> list[Pin]:
    """Return a pin for every package in uv.lock except the project.

    Markers are ignored, so a package for another platform or Python version
    is included.
    """
    pins = []
    for package in tomllib.loads(text).get("package", []):
        if package.get("source") == {"virtual": "."}:
            continue
        name = package.get("name")
        if not isinstance(name, str) or not NAME.fullmatch(name):
            raise AuditConfigError("uv.lock has a package with no usable name")
        version = package.get("version")
        if not isinstance(version, str) or not VERSION.fullmatch(version):
            raise AuditConfigError(f"{name} has no usable version in uv.lock")
        pins.append(Pin(name, version))
    return pins


def batches(pins: Iterable[Pin]) -> list[list[Pin]]:
    """Split pins into lists that never repeat a package name.

    pip-audit refuses one name at two versions, and uv.lock can hold two
    versions of a package for different platforms or Python versions.
    """
    result: list[dict[str, Pin]] = []
    for pin in dict.fromkeys(pins):
        name = normalize(pin.name)
        for batch in result:
            if name not in batch:
                batch[name] = pin
                break
        else:
            result.append({name: pin})
    return [list(batch.values()) for batch in result]


def check_exception_packages(accepted: list[AcceptedException], lock: str) -> None:
    """Refuse an exception for a package the audit does not check.

    That is a package uv.lock no longer has, or the project.
    """
    locked = {
        normalize(package["name"])
        for package in tomllib.loads(lock)["package"]
        if package.get("source") != {"virtual": "."}
    }
    for exception in accepted:
        if normalize(exception.package) not in locked:
            raise AuditConfigError(
                f"exception {exception.id}: {exception.package} is not a "
                "package the audit checks in uv.lock; remove the exception"
            )


@dataclass(frozen=True)
class Finding:
    """A known vulnerability pip-audit found in a locked package."""

    package: str
    version: str
    id: str
    fix_versions: tuple[str, ...]


def unaccepted_findings(
    report: object, accepted: list[AcceptedException]
) -> list[Finding]:
    """Return the vulnerabilities in a pip-audit JSON report no exception covers.

    An exception covers a vulnerability only in its own package, matched by
    the vulnerability's id or any of its aliases. An advisory pip-audit
    repeats for a package is returned once.
    """
    if not isinstance(report, dict) or not isinstance(report.get("dependencies"), list):
        raise AuditConfigError("pip-audit's report has no dependencies list")
    covered = {(normalize(item.package), item.id) for item in accepted}
    found: dict[tuple[str, str, str], Finding] = {}
    for dependency in report["dependencies"]:
        package = normalize(dependency["name"])
        for vuln in dependency.get("vulns", []):
            ids = {vuln["id"], *vuln.get("aliases", [])}
            if any((package, advisory) in covered for advisory in ids):
                continue
            version = dependency.get("version", "")
            found.setdefault(
                (package, version, vuln["id"]),
                Finding(
                    dependency["name"],
                    version,
                    vuln["id"],
                    tuple(vuln.get("fix_versions", [])),
                ),
            )
    return list(found.values())


def check_report(report: object, pins: list[Pin]) -> int:
    """Refuse a report that is malformed, or leaves out or skips a pin.

    Returns how many vulnerabilities it lists.
    """
    reported: set[tuple[str, str]] = set()
    total = 0
    try:
        for row in report["dependencies"]:  # type: ignore[index]
            if "skip_reason" in row:
                raise AuditConfigError(
                    f"pip-audit skipped {row['name']}: {row['skip_reason']}"
                )
            reported.add((normalize(row["name"]), row["version"]))
            for vuln in row["vulns"]:
                # Each must be there: id, aliases, and fix_versions.
                _ = vuln["id"], tuple(vuln["aliases"]), tuple(vuln["fix_versions"])
                total += 1
    except (KeyError, TypeError):
        raise AuditConfigError(
            "pip-audit's report is not in the expected form"
        ) from None
    missing = [
        str(pin) for pin in pins if (normalize(pin.name), pin.version) not in reported
    ]
    if missing:
        raise AuditConfigError(f"pip-audit did not report on {', '.join(missing)}")
    return total


def pip_audit_command(requirements: Path, report: Path) -> list[str]:
    """Build the pip-audit command for a requirements file of pins."""
    return [
        sys.executable,
        "-m",
        "pip_audit",
        "--requirement",
        str(requirements),
        # uv.lock lists every package, so nothing is resolved or installed.
        # uv checks the hashes against uv.lock when it installs.
        "--no-deps",
        "--disable-pip",
        "--strict",
        "--vulnerability-service",
        "osv",
        "--progress-spinner",
        "off",
        # Exceptions are applied here, per package, not with --ignore-vuln,
        # which would hide an advisory in every package it covers.
        "--format",
        "json",
        "--output",
        str(report),
    ]


def run_pip_audit(pins: list[Pin]) -> object:
    """Run pip-audit on the pins and return its report, checked for completeness."""
    with tempfile.TemporaryDirectory() as directory:
        requirements = Path(directory) / "requirements.txt"
        report_file = Path(directory) / "report.json"
        requirements.write_text("".join(f"{pin}\n" for pin in pins), encoding="utf-8")
        status = subprocess.run(  # noqa: S603 - a fixed command, no shell
            pip_audit_command(requirements, report_file), check=False
        ).returncode
        # pip-audit exits 1 when it finds any vulnerability, accepted ones
        # included. Any other non-zero exit is an error, such as --strict
        # refusing a package it could not audit.
        if status not in (0, 1):
            raise AuditConfigError(f"pip-audit failed with exit status {status}")
        try:
            report: object = json.loads(report_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise AuditConfigError("pip-audit gave no report") from None
    if check_report(report, pins) == 0 and status == 1:
        # Exit 1 with nothing found is an error pip-audit reported.
        raise AuditConfigError(
            "pip-audit failed with exit status 1 and reported no vulnerability"
        )
    return report


def main() -> int:
    today = dt.datetime.now(dt.UTC).date()
    lock = LOCK_FILE.read_text(encoding="utf-8")
    try:
        accepted = load_exceptions(EXCEPTIONS_FILE.read_text(encoding="utf-8"), today)
        check_lock_sources(lock)
        pins = uv_lock_pins(lock)
        check_exception_packages(accepted, lock)
        found = [
            finding
            for batch in batches(pins)
            for finding in unaccepted_findings(run_pip_audit(batch), accepted)
        ]
    except AuditConfigError as error:
        print(f"audit_dependencies: {error}", file=sys.stderr)
        return 1
    for exception in accepted:
        print(
            f"Accepted until {exception.expires.isoformat()}: "
            f"{exception.id} in {exception.package}"
        )
    for finding in found:
        fixes = ", ".join(finding.fix_versions) or "no fixed version"
        print(f"{finding.package} {finding.version}: {finding.id} (fixed in {fixes})")
    if found:
        print(
            f"audit_dependencies: {len(found)} known vulnerabilities", file=sys.stderr
        )
        return 1
    print(
        f"Audited {len(pins)} locked packages: no known vulnerability apart "
        "from accepted exceptions."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
