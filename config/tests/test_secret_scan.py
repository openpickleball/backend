"""The secret scan workflow keeps its shape (issue #103).

gitleaks scans the full history on every pull request and push to main.
The binary is downloaded at a pinned version and checked against a
sha256 written in the workflow, since Dependabot cannot update it.
"""

import re
from pathlib import Path
from typing import Any

import yaml

BASE_DIR = Path(__file__).resolve().parent.parent.parent
WORKFLOW = BASE_DIR / ".github/workflows/secrets.yml"


def _workflow() -> dict[Any, Any]:
    data = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def _steps() -> list[dict[str, Any]]:
    steps: list[dict[str, Any]] = _workflow()["jobs"]["gitleaks"]["steps"]
    return steps


def test_it_runs_on_every_pull_request_and_push_to_main() -> None:
    # PyYAML reads the bare key "on" as True.
    triggers = _workflow()[True]

    assert triggers["pull_request"] is None
    assert triggers["push"] == {"branches": ["main"]}
    assert "workflow_dispatch" in triggers


def test_it_only_reads() -> None:
    assert _workflow()["permissions"] == {"contents": "read"}


def test_the_job_is_named_gitleaks() -> None:
    assert _workflow()["jobs"]["gitleaks"]["name"] == "gitleaks"


def test_checkout_fetches_the_whole_history_without_credentials() -> None:
    [checkout] = [step for step in _steps() if "uses" in step]

    assert checkout["uses"].startswith("actions/checkout@")
    assert checkout["with"] == {"fetch-depth": 0, "persist-credentials": False}


def test_the_binary_is_pinned_and_checked() -> None:
    [install] = [step for step in _steps() if step.get("name") == "Install gitleaks"]

    assert re.fullmatch(r"\d+\.\d+\.\d+", install["env"]["GITLEAKS_VERSION"])
    assert re.fullmatch(r"[0-9a-f]{64}", install["env"]["GITLEAKS_SHA256"])
    assert "sha256sum -c" in install["run"]
    assert "set -euo pipefail" in install["run"]
    # Checked before it is unpacked.
    assert install["run"].index("sha256sum -c") < install["run"].index("tar ")


def test_the_scan_covers_history_and_redacts() -> None:
    [scan] = [step for step in _steps() if step.get("name") == "Scan the history"]

    assert " git " in scan["run"]
    assert "--redact" in scan["run"]
    assert "--exit-code 1" in scan["run"]
