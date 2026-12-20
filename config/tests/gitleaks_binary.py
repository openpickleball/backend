"""Find the gitleaks binary the secret scan tests run (#709).

The tests run gitleaks from the GITLEAKS variable or PATH. CI runs the
same self-test in the gitleaks job with the workflow's pinned binary.
"""

import os
import shutil
from pathlib import Path

import yaml

BASE_DIR = Path(__file__).resolve().parent.parent.parent
WORKFLOW = BASE_DIR / ".github/workflows/secrets.yml"


def pinned_gitleaks_version() -> str:
    """Return the gitleaks version the Secrets workflow installs."""
    data = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    steps = data["jobs"]["gitleaks"]["steps"]
    [install] = [step for step in steps if step.get("name") == "Install gitleaks"]
    return str(install["env"]["GITLEAKS_VERSION"])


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
    return candidate, ""
