"""Deploy refuses a tagged commit that is not on main (#492).

A tag named ``origin/main`` is found before the remote branch of that
short name, so the step must name the branch in full. These tests run the
step's own script against throwaway git repositories.
"""

import os
import subprocess
from pathlib import Path

import pytest
import yaml

DEPLOY = (
    Path(__file__).resolve().parent.parent.parent
    / ".github"
    / "workflows"
    / "deploy.yml"
)
STEP_NAME = "The tagged commit is on main"


def _environment() -> dict[str, str]:
    """This process's environment without git's settings or any config file."""
    environment = {
        name: value for name, value in os.environ.items() if not name.startswith("GIT_")
    }
    return environment | {
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_SYSTEM": os.devnull,
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@example.com",
    }


def _git(repository: Path, *arguments: str) -> str:
    result = subprocess.run(
        ["git", *arguments],
        cwd=repository,
        env=_environment(),
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout.strip()


def _commit(repository: Path, message: str) -> str:
    _git(repository, "commit", "--quiet", "--allow-empty", "--message", message)
    return _git(repository, "rev-parse", "HEAD")


def _run_step(checkout: Path) -> subprocess.CompletedProcess[str]:
    """Run the step on the checked out commit, as GitHub runs bash."""
    workflow = yaml.safe_load(DEPLOY.read_text(encoding="utf-8"))
    (script,) = [
        step["run"]
        for step in workflow["jobs"]["image"]["steps"]
        if step.get("name") == STEP_NAME
    ]
    return subprocess.run(
        ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", script],
        cwd=checkout,
        env=_environment() | {"GITHUB_OUTPUT": str(checkout / "output.txt")},
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.fixture
def off_main(tmp_path: Path) -> Path:
    """A checkout of a commit that the remote branch main does not hold."""
    _git(tmp_path, "init", "--quiet", "--initial-branch=work")
    on_main = _commit(tmp_path, "On main")
    _git(tmp_path, "update-ref", "refs/remotes/origin/main", on_main)
    _commit(tmp_path, "Not on main")
    return tmp_path


def test_a_commit_on_main_passes(off_main: Path) -> None:
    _git(off_main, "checkout", "--quiet", "refs/remotes/origin/main")
    commit = _git(off_main, "rev-parse", "HEAD")
    result = _run_step(off_main)
    assert result.returncode == 0, result.stdout + result.stderr
    assert (off_main / "output.txt").read_text(encoding="utf-8") == (
        f"commit={commit}\n"
    )


def test_a_commit_off_main_fails(off_main: Path) -> None:
    result = _run_step(off_main)
    assert result.returncode == 1
    assert "is not on main." in result.stdout


@pytest.mark.parametrize("ref", ["refs/tags/origin/main", "refs/heads/origin/main"])
def test_a_ref_named_origin_main_does_not_pass(off_main: Path, ref: str) -> None:
    _git(off_main, "update-ref", ref, "HEAD")
    result = _run_step(off_main)
    assert result.returncode == 1
    assert "is not on main." in result.stdout
    assert not (off_main / "output.txt").exists()
