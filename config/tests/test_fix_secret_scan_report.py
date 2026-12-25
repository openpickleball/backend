"""The secret scan prints a report a maintainer can act on (issue #103).

Without -v, a failed scan printed only a count of leaks, with no file,
commit, or fingerprint, so a finding could not be checked or listed in
.gitleaksignore. --redact stays, so a secret prints as REDACTED.
"""

import re
from pathlib import Path
from typing import Any

import yaml

BASE_DIR = Path(__file__).resolve().parent.parent.parent
WORKFLOW = BASE_DIR / ".github/workflows/secrets.yml"
RUNBOOK = BASE_DIR / "docs/runbooks/data-store-access.md"
VERBOSE = re.compile(r"(?<!\S)(-v|--verbose)(?!\S)")


SCAN_SCRIPT = BASE_DIR / "scripts/scan_secrets.sh"


def _scan_step() -> dict[str, Any]:
    data = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    steps: list[dict[str, Any]] = data["jobs"]["gitleaks"]["steps"]
    for step in steps:
        if "scripts/scan_secrets.sh" in step.get("run", ""):
            return step
    raise AssertionError("no scan step")


def test_the_workflow_scan_is_verbose_and_redacted() -> None:
    # The step runs the script (#709), which holds the gitleaks command.
    assert _scan_step()
    run = SCAN_SCRIPT.read_text(encoding="utf-8")

    assert VERBOSE.search(run)
    assert "--redact" in run


def test_the_runbook_local_scan_is_verbose_and_redacted() -> None:
    text = RUNBOOK.read_text(encoding="utf-8")
    # The local scan runs the workflow's script, so it is the same scan.
    assert "bash scripts/scan_secrets.sh" in text
    lines = [line for line in text.splitlines() if "gitleaks git" in line]

    for line in lines:
        assert VERBOSE.search(line)
        assert "--redact" in line
