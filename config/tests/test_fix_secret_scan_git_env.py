"""Tests under config/tests never inherit git's repository variables (#709).

git sets GIT_DIR and similar variables for hooks and for `rebase -x` in a
linked worktree. A test that ran git in a throwaway repository with them
set wrote its commits and config into the developer's real repository.
"""

import os
import subprocess
from pathlib import Path

import pytest

from config.tests.git_env import clear_git_repository_variables


def _local_env_vars() -> list[str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    return subprocess.run(
        ["git", "rev-parse", "--local-env-vars"],
        capture_output=True,
        text=True,
        check=True,
        env=env,
    ).stdout.split()


def test_the_helper_removes_gits_repository_variables(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "elsewhere/.git"))
    monkeypatch.setenv("GIT_INDEX_FILE", str(tmp_path / "elsewhere/index"))
    monkeypatch.setenv("GIT_WORK_TREE", str(tmp_path / "elsewhere"))

    clear_git_repository_variables(monkeypatch)

    for name in ("GIT_DIR", "GIT_INDEX_FILE", "GIT_WORK_TREE"):
        assert name not in os.environ, name


def test_no_test_starts_with_gits_repository_variables() -> None:
    # An autouse fixture in config/tests/conftest.py has already run.
    for name in _local_env_vars():
        assert name not in os.environ, name


def _git(*args: str, cwd: Path) -> str:
    return subprocess.run(
        [
            "git",
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.com",
            "-c",
            "commit.gpgsign=false",
            *args,
        ],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=True,
    ).stdout


def test_git_in_a_throwaway_repository_leaves_the_named_one_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    other = tmp_path / "other"
    _git("init", "-q", "-b", "main", str(other), cwd=tmp_path)
    _git("commit", "-q", "--allow-empty", "-m", "Other commit", cwd=other)
    log_before = _git("log", "--all", "--format=%H %s", cwd=other)
    config_before = (other / ".git/config").read_text(encoding="utf-8")
    monkeypatch.setenv("GIT_DIR", str(other / ".git"))

    clear_git_repository_variables(monkeypatch)
    work = tmp_path / "work"
    _git("init", "-q", "-b", "main", str(work), cwd=tmp_path)
    (work / "notes.txt").write_text("notes\n", encoding="utf-8")
    _git("add", "notes.txt", cwd=work)
    _git("commit", "-q", "-m", "Add notes", cwd=work)
    _git("config", "--local", "test.marker", "work", cwd=work)

    monkeypatch.delenv("GIT_DIR", raising=False)
    assert _git("log", "--all", "--format=%H %s", cwd=other) == log_before
    assert (other / ".git/config").read_text(encoding="utf-8") == config_before
    assert _git("log", "--format=%s", cwd=work) == "Add notes\n"
