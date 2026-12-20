"""Review fixes for the secret scan's self-test and its limits (#709).

The behavior tests ran any gitleaks found, whatever its version. The
self-test wrote into the caller's repository when git's repository
variables (GIT_DIR) were set, as git sets them for hooks and for
`rebase -x` in a linked worktree. And a shallow clone passed the scan
with only its last commit scanned.
"""

import subprocess
from pathlib import Path

import pytest

from config.tests.gitleaks_binary import (
    candidate_gitleaks,
    pinned_gitleaks,
    pinned_gitleaks_version,
)

BASE_DIR = Path(__file__).resolve().parent.parent.parent
CHECK_SCRIPT = BASE_DIR / "scripts/check_scan_secrets.sh"
SCAN_SCRIPT = BASE_DIR / "scripts/scan_secrets.sh"


def _fake_gitleaks(tmp_path: Path, version: str) -> Path:
    fake = tmp_path / "gitleaks"
    fake.write_text(f"#!/bin/sh\necho {version}\nexit 1\n", encoding="utf-8")
    fake.chmod(0o755)
    return fake


def test_another_gitleaks_version_is_not_used(tmp_path: Path) -> None:
    fake = _fake_gitleaks(tmp_path, "8.18.4")

    path, reason = pinned_gitleaks(str(fake))

    assert path is None
    assert "8.18.4" in reason
    assert pinned_gitleaks_version() in reason


def test_the_pinned_gitleaks_version_is_used(tmp_path: Path) -> None:
    fake = _fake_gitleaks(tmp_path, pinned_gitleaks_version())

    path, reason = pinned_gitleaks(str(fake))

    assert path == str(fake)
    assert reason == ""


def test_no_gitleaks_is_not_used() -> None:
    path, reason = pinned_gitleaks(None)

    assert path is None
    assert "GITLEAKS" in reason


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=True,
    ).stdout


def _caller_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "caller"
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    _git(repo, "config", "user.name", "Caller")
    _git(repo, "config", "user.email", "caller@example.com")
    _git(repo, "config", "commit.gpgsign", "false")
    (repo / "readme.txt").write_text("caller\n", encoding="utf-8")
    _git(repo, "add", "readme.txt")
    _git(repo, "commit", "-q", "-m", "Add readme")
    return repo


def test_the_self_test_leaves_the_callers_repository_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gitleaks, reason = pinned_gitleaks(candidate_gitleaks())
    if gitleaks is None:
        pytest.skip(reason)
    caller = _caller_repo(tmp_path)
    log_before = _git(caller, "log", "--all", "--format=%H %s")
    config_before = _git(caller, "config", "--local", "--list")
    monkeypatch.setenv("GIT_DIR", str(caller / ".git"))

    result = subprocess.run(
        ["bash", str(CHECK_SCRIPT), gitleaks],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
        timeout=300,
    )

    monkeypatch.delenv("GIT_DIR")
    assert _git(caller, "log", "--all", "--format=%H %s") == log_before
    assert _git(caller, "config", "--local", "--list") == config_before
    assert result.returncode == 0, result.stdout + result.stderr


def test_the_scan_refuses_a_shallow_clone() -> None:
    script = SCAN_SCRIPT.read_text(encoding="utf-8")

    assert "git rev-parse --is-shallow-repository" in script
    assert "This is a shallow clone, so the history was not fully scanned." in script


def test_both_scripts_clear_gits_repository_variables() -> None:
    for script in (SCAN_SCRIPT, CHECK_SCRIPT):
        text = script.read_text(encoding="utf-8")
        assert "unset $(git rev-parse --local-env-vars)" in text, script
    check = CHECK_SCRIPT.read_text(encoding="utf-8")
    assert check.index("--local-env-vars") < check.index("export GIT_CONFIG_GLOBAL")
