"""The secret scan workflow keeps its shape (issue #103).

gitleaks scans the full history on every pull request and push to main.
The binary is downloaded at a pinned version and checked against a
sha256 written in the workflow, since Dependabot cannot update it.
"""

import re
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from config.tests.gitleaks_binary import candidate_gitleaks, pinned_gitleaks

BASE_DIR = Path(__file__).resolve().parent.parent.parent
WORKFLOW = BASE_DIR / ".github/workflows/secrets.yml"
# The scan's logic lives in a script, so the job and a self-test run the
# same code (#709).
SCAN_SCRIPT = BASE_DIR / "scripts/scan_secrets.sh"
CHECK_SCRIPT = BASE_DIR / "scripts/check_scan_secrets.sh"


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
    run = _scan_run()

    assert '"$gitleaks" git ' in run
    assert "--redact" in run
    assert "--exit-code 1" in run


# Review fixes (#103): a pull request must not be able to quiet its own
# finding, and a finding on an unrelated branch must not fail every pull
# request.

# Each option keeps git from leaving content out of the log gitleaks reads
# (#800). scripts/check_scan_secrets.sh shows what most of them catch.
LOG_OPTS = (
    "--remerge-diff --root --text --no-textconv --no-ext-diff --no-relative "
    "--no-renames --no-color"
)
GITLEAKSIGNORE = BASE_DIR / ".gitleaksignore"
FINGERPRINT = re.compile(r"[0-9a-f]{40}:[^:\s]+:[a-z0-9-]+:\d+")


def _scan_run() -> str:
    return SCAN_SCRIPT.read_text(encoding="utf-8")


def _step_run(name: str) -> str:
    [step] = [step for step in _steps() if step.get("name") == name]
    run: str = step["run"]
    return run


def test_inline_allow_comments_are_ignored() -> None:
    assert "--ignore-gitleaks-allow" in _scan_run()


def test_the_scan_uses_only_the_default_rules() -> None:
    # An explicit --config wins over GITLEAKS_CONFIG and a .gitleaks.toml
    # in the repository, which a pull request could add.
    run = _scan_run()
    assert "unset GITLEAKS_CONFIG GITLEAKS_CONFIG_TOML" in run
    match = re.search(r'--config "?(\$\{?\w+\}?/[\w./-]+)"?', run)
    assert match, run
    config_path = match.group(1)
    # The script writes that file itself, then passes it.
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
    run = _scan_run()

    # The revision defaults to HEAD, and the workflow passes HEAD.
    assert 'revision="${2:-HEAD}"' in run
    assert f'--log-opts="{LOG_OPTS} $revision"' in run
    assert "--all" not in run
    assert "--branches" not in run
    # Every line is pinned, so nothing else can be scanned or run here.
    # test_secret_scan_workflow_commands.py shows what the other lines do.
    assert _step_run("Scan the history").splitlines() == [
        "set -euo pipefail",
        'token="$(openssl rand -hex 16)"',
        'echo "::stop-commands::$token"',
        "status=0",
        'bash scripts/scan_secrets.sh "$RUNNER_TEMP/gitleaks" HEAD 2>&1 || status=$?',
        "printf '\\n::%s::\\n' \"$token\"",
        'exit "$status"',
    ]


# The scan fails when it cannot scan everything (#709).


def test_merge_commits_are_scanned_with_what_they_changed_by_hand() -> None:
    # Without --remerge-diff, git log shows nothing for a merge commit, so
    # a key added while resolving a conflict was never scanned.
    assert "--remerge-diff" in _scan_run()


def test_the_scan_ignores_the_callers_git_config_and_replacements() -> None:
    # The unset clears GIT_NO_REPLACE_OBJECTS, so the export comes after it.
    lines = _scan_run().splitlines()
    export = (
        "export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1 "
        "GIT_NO_REPLACE_OBJECTS=1"
    )

    assert export in lines
    assert lines.index("unset $(git rev-parse --local-env-vars)") < lines.index(export)


def test_the_scan_prints_the_ignore_entries_before_scanning() -> None:
    run = _scan_run()
    message = "Findings with these fingerprints in .gitleaksignore are skipped:"

    assert message in run
    assert run.index(message) < run.index('"$gitleaks" git ')


def test_the_scan_refuses_a_merge_of_three_or_more_branches() -> None:
    run = _scan_run()

    assert 'git rev-list --min-parents=3 "$revision"' in run
    assert "Merge one branch at a time instead, then push again." in run


def test_the_scan_fails_on_a_gitleaks_error_or_no_commits() -> None:
    run = _scan_run()

    assert "'^[^ ]+ (ERR|FTL|PNC) |stderr is not empty'" in run
    assert "gitleaks reported an error, so the history was not fully scanned." in run
    assert "'(^| )[1-9][0-9]* commits scanned\\.'" in run
    assert "gitleaks scanned no commits, so the history was not fully scanned." in run
    # The log has colour codes, which are removed before the checks.
    assert "sed $'s/\\x1b\\\\[[0-9;]*m//g'" in run


def test_the_scripts_stop_on_the_first_error() -> None:
    for script in (SCAN_SCRIPT, CHECK_SCRIPT):
        assert "set -euo pipefail" in script.read_text(encoding="utf-8"), script


def test_the_job_checks_the_scan_before_scanning() -> None:
    names = [step.get("name") for step in _steps()]

    assert names.index("Install gitleaks") < names.index("Check the scan")
    assert names.index("Check the scan") < names.index("Scan the history")
    assert (
        _step_run("Check the scan").strip()
        == 'bash scripts/check_scan_secrets.sh "$RUNNER_TEMP/gitleaks"'
    )


def test_the_upgrade_comment_says_to_check_the_scan() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")
    comment = text[
        text.index("Dependabot cannot update") : text.index("- name: Install")
    ]

    assert "Check the scan" in comment
    assert "scripts/scan_secrets.sh" in comment


def test_the_scan_catches_what_it_must_and_fails_when_incomplete() -> None:
    # The same self-test runs in the gitleaks job on every pull request.
    # Only the workflow's pinned gitleaks version is used (#709 review).
    gitleaks, reason = pinned_gitleaks(candidate_gitleaks())
    if gitleaks is None:
        pytest.skip(reason)

    result = subprocess.run(
        ["bash", str(CHECK_SCRIPT), gitleaks],
        cwd=BASE_DIR,
        capture_output=True,
        text=True,
        check=False,
        timeout=300,
    )

    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    for case in (
        "clean history",
        "key in a commit",
        "key added while resolving a merge conflict",
        "inline allow comment",
        "repository config",
        "octopus merge",
        "revision that does not exist",
        "missing object",
        "no commits",
        "shallow clone",
        "diff turned off in .gitattributes",
        "file with a NUL byte",
        "rename from a skipped path",
        "root commit left out by git config",
        "replaced commit",
        "finding listed in .gitleaksignore",
        "key added in a merge with no conflict",
        "git log that stops early",
    ):
        assert f"ok: {case}" in output, output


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
