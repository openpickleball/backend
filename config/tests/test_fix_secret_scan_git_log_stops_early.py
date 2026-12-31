"""The secret scan fails when git log stops early (issue #923).

gitleaks reads the history from a git log it starts itself. When that git log
is killed, it prints no error, and gitleaks reports "no leaks found" for the
part it read. These tests run the real scripts/scan_secrets.sh with a stand-in
for gitleaks, so they also run where gitleaks is not installed.
scripts/check_scan_secrets.sh has the same case with the real gitleaks.
"""

import os
import shlex
import shutil
import subprocess
from pathlib import Path

import pytest

BASE_DIR = Path(__file__).resolve().parent.parent.parent
SCAN_SCRIPT = BASE_DIR / "scripts/scan_secrets.sh"
MESSAGE = "git log did not finish, so the history was not fully scanned."

# gitleaks 8.30.1 runs git log this way and ignores how it exited.
GIT_LOG = """\
status=0
git -C . log --format='subject: %s' HEAD || status=$?
echo "git log exited $status"
"""


def _write_script(path: Path, body: str) -> Path:
    path.write_text(f"#!/usr/bin/env bash\n{body}", encoding="utf-8")
    path.chmod(0o755)
    return path


@pytest.fixture
def env() -> dict[str, str]:
    """The environment without the caller's git settings."""
    kept = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    return kept | {
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": "Scan Check",
        "GIT_AUTHOR_EMAIL": "scan-check@example.com",
        "GIT_COMMITTER_NAME": "Scan Check",
        "GIT_COMMITTER_EMAIL": "scan-check@example.com",
    }


@pytest.fixture
def repo(tmp_path: Path, env: dict[str, str]) -> Path:
    """A repository with two commits."""
    path = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", "-b", "main", str(path)], env=env, check=True)
    for subject in ("Add notes", "Change notes"):
        subprocess.run(
            ["git", "commit", "-q", "--allow-empty", "-m", subject],
            cwd=path,
            env=env,
            check=True,
        )
    return path


def _scan(
    repo: Path, env: dict[str, str], *, git_logs: int = 1, status: int = 0
) -> subprocess.CompletedProcess[str]:
    """Scan with a stand-in gitleaks that runs git log this many times."""
    gitleaks = _write_script(
        repo.parent / "gitleaks",
        GIT_LOG * git_logs + f"echo '2 commits scanned.'\nexit {status}\n",
    )
    return subprocess.run(
        ["bash", str(SCAN_SCRIPT), str(gitleaks)],
        cwd=repo,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        check=False,
        timeout=60,
    )


def _with_killed_git_log(tmp_path: Path, env: dict[str, str]) -> dict[str, str]:
    """Put a git first on PATH whose log exits 137 and prints no error."""
    git = shutil.which("git")
    assert git is not None
    directory = tmp_path / "killed-git"
    directory.mkdir()
    _write_script(
        directory / "git",
        f'if [ "${{3:-}}" = log ]; then exit 137; fi\nexec {shlex.quote(git)} "$@"\n',
    )
    return env | {"PATH": f"{directory}{os.pathsep}{env['PATH']}"}


def test_a_git_log_that_is_killed_fails_the_scan(
    tmp_path: Path, repo: Path, env: dict[str, str]
) -> None:
    result = _scan(repo, _with_killed_git_log(tmp_path, env))

    # gitleaks sees the same exit status as without the scan's wrapper.
    assert "git log exited 137" in result.stdout, result.stdout
    assert result.returncode == 3, result.stdout
    assert MESSAGE in result.stdout


def test_a_git_log_that_finishes_passes_with_its_output_unchanged(
    repo: Path, env: dict[str, str]
) -> None:
    result = _scan(repo, env)

    assert result.returncode == 0, result.stdout
    assert "subject: Change notes\nsubject: Add notes\n" in result.stdout
    assert MESSAGE not in result.stdout


# With no git log, or two, the script cannot tell that the one gitleaks read
# from finished.
@pytest.mark.parametrize("git_logs", [0, 2])
def test_anything_but_one_git_log_fails_the_scan(
    repo: Path, env: dict[str, str], git_logs: int
) -> None:
    result = _scan(repo, env, git_logs=git_logs)

    assert result.returncode == 3, result.stdout
    assert MESSAGE in result.stdout


def test_a_leak_still_exits_1(repo: Path, env: dict[str, str]) -> None:
    result = _scan(repo, env, status=1)

    assert result.returncode == 1, result.stdout
    assert MESSAGE not in result.stdout
