"""The secret scan workflow keeps its shape (issue #103).

gitleaks scans the full history on every pull request and push to main.
The binary is downloaded at a pinned version and checked against a
sha256 written in the workflow, since Dependabot cannot update it.
"""

import re
import subprocess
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


# Review fixes (#103): a pull request must not be able to quiet its own
# finding, and a finding on an unrelated branch must not fail every pull
# request.

GITLEAKSIGNORE = BASE_DIR / ".gitleaksignore"
FINGERPRINT = re.compile(r"[0-9a-f]{40}:[^:\s]+:[a-z0-9-]+:\d+")


def _scan_run() -> str:
    [scan] = [step for step in _steps() if step.get("name") == "Scan the history"]
    run: str = scan["run"]
    return run


def test_inline_allow_comments_are_ignored() -> None:
    assert "--ignore-gitleaks-allow" in _scan_run()


def test_the_scan_uses_only_the_default_rules() -> None:
    # An explicit --config wins over GITLEAKS_CONFIG and a .gitleaks.toml
    # in the repository, which a pull request could add.
    run = _scan_run()
    match = re.search(r'--config "?(\$RUNNER_TEMP/[\w./-]+)"?', run)
    assert match, run
    config_path = match.group(1)
    # The step writes that file itself, then passes it.
    assert run.count(config_path) >= 2, run
    assert "[extend]" in run
    assert "useDefault = true" in run
    for step in _steps():
        assert not any(key.startswith("GITLEAKS_CONFIG") for key in step.get("env", {}))
    workflow = _workflow()
    assert not any(key.startswith("GITLEAKS") for key in workflow.get("env", {}))
    assert not any(
        key.startswith("GITLEAKS")
        for key in workflow["jobs"]["gitleaks"].get("env", {})
    )


def test_the_scan_covers_only_the_checked_out_history() -> None:
    assert "--log-opts=HEAD" in _scan_run()


def test_no_gitleaks_config_is_tracked() -> None:
    tracked = subprocess.run(
        ["git", "ls-files", "--", ".gitleaks.toml", "**/.gitleaks.toml"],
        cwd=BASE_DIR,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert tracked == ""


def test_the_checksum_line_uses_the_pinned_sha() -> None:
    [install] = [step for step in _steps() if step.get("name") == "Install gitleaks"]
    [line] = [line for line in install["run"].splitlines() if "sha256sum -c" in line]

    assert "${GITLEAKS_SHA256}" in line
    assert "${tarball}" in line


def test_every_ignore_entry_is_a_fingerprint_under_a_comment() -> None:
    lines = GITLEAKSIGNORE.read_text(encoding="utf-8").splitlines()
    previous = ""
    entries = 0
    for line in lines:
        stripped = line.strip()
        if stripped and not stripped.startswith("#"):
            assert FINGERPRINT.fullmatch(stripped), stripped
            # Each group of entries has a comment line directly above it.
            assert previous.startswith("#") or FINGERPRINT.fullmatch(previous), stripped
            entries += 1
        previous = stripped
    assert entries
