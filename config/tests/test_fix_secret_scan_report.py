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


def _scan_step() -> dict[str, Any]:
    data = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    steps: list[dict[str, Any]] = data["jobs"]["gitleaks"]["steps"]
    for step in steps:
        if 'gitleaks" git' in step.get("run", "") or " git " in step.get("run", ""):
            return step
    raise AssertionError("no gitleaks git step")


def test_the_workflow_scan_is_verbose_and_redacted() -> None:
    run = _scan_step()["run"]

    assert VERBOSE.search(run)
    assert "--redact" in run


def test_the_runbook_local_scan_is_verbose_and_redacted() -> None:
    lines = [
        line
        for line in RUNBOOK.read_text(encoding="utf-8").splitlines()
        if "gitleaks git" in line
    ]

    assert lines
    for line in lines:
        assert VERBOSE.search(line)
        assert "--redact" in line
