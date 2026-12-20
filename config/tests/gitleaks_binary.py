"""Find the gitleaks binary the secret scan tests run (#709).

The tests run gitleaks from the GITLEAKS variable or PATH, and only when
it is the version the Secrets workflow pins: another version can fail
the self-test for reasons unrelated to the scan. CI runs the same
self-test in the gitleaks job with the pinned binary.
"""

import os
import shutil
import subprocess
from pathlib import Path

import yaml

BASE_DIR = Path(__file__).resolve().parent.parent.parent
WORKFLOW = BASE_DIR / ".github/workflows/secrets.yml"


def pinned_gitleaks_version() -> str:
    """Return the gitleaks version the Secrets workflow installs."""
    data = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    steps = data["jobs"]["gitleaks"]["steps"]
    [install] = [step for step in steps if step.get("name") == "Install gitleaks"]
    version = install["env"]["GITLEAKS_VERSION"]
    if not isinstance(version, str):
        # An unquoted 8.40 reads as the number 8.4.
        msg = (
            f"GITLEAKS_VERSION in {WORKFLOW.name} reads as {version!r}, not a "
            'string: quote the version, such as "8.40.0"'
        )
        raise ValueError(msg)
    return version


def candidate_gitleaks() -> str | None:
    """Return the gitleaks from GITLEAKS or PATH, if there is one."""
    return os.environ.get("GITLEAKS") or shutil.which("gitleaks")


def pinned_gitleaks(candidate: str | None) -> tuple[str | None, str]:
    """Return the binary to run, or None and the reason to skip."""
    if candidate is None:
        return None, (
            "no gitleaks binary (set GITLEAKS or put it on PATH); "
            "the gitleaks job runs this check in CI"
        )
    try:
        result = subprocess.run(
            [candidate, "version"],
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        return None, f"gitleaks at {candidate} could not run ({error})"
    found = result.stdout.strip()
    pinned = pinned_gitleaks_version()
    if found != pinned:
        return None, (
            f"gitleaks at {candidate} is version {found or 'unknown'}, "
            f"not {pinned}, the version the Secrets workflow pins"
        )
    return candidate, ""
