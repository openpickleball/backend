"""Publish image refuses a commit that is not on main (#492).

The job's guard compares branch names, and a tag push reports the tag's
name as its branch, so the name alone does not prove the commit is on
main. These tests run the step's own script against throwaway git
repositories.
"""

import os
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

PUBLISH = (
    Path(__file__).resolve().parent.parent.parent
    / ".github"
    / "workflows"
    / "publish-image.yml"
)
STEP_NAME = "The commit is on main"


def _steps() -> list[dict[str, Any]]:
    workflow = yaml.safe_load(PUBLISH.read_text(encoding="utf-8"))
    (job,) = workflow["jobs"].values()
    steps = job["steps"]
    assert isinstance(steps, list)
    return steps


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


def _run_step(repository: Path, commit: str) -> subprocess.CompletedProcess[str]:
    scripts = [step["run"] for step in _steps() if step.get("name") == STEP_NAME]
    assert len(scripts) == 1, f"publish-image.yml has no step named {STEP_NAME!r}"
    # The command GitHub runs for `shell: bash`.
    return subprocess.run(
        ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", scripts[0]],
        cwd=repository,
        env=_environment() | {"COMMIT": commit},
        capture_output=True,
        text=True,
        check=False,
    )


class Checkout:
    """A repository as the checkout step leaves it: main is a remote branch."""

    def __init__(self, path: Path) -> None:
        self.path = path
        _git(path, "init", "--quiet", "--initial-branch=work")
        self.older = _commit(path, "On main")
        self.main = _commit(path, "Newest on main")
        _git(path, "update-ref", "refs/remotes/origin/main", self.main)
        self.elsewhere = _commit(path, "On another branch")
        _git(path, "update-ref", "refs/remotes/origin/other", self.elsewhere)


@pytest.fixture
def checkout(tmp_path: Path) -> Checkout:
    return Checkout(tmp_path)


def test_the_check_runs_right_after_the_checkout() -> None:
    steps = _steps()
    assert steps[0]["uses"].startswith("actions/checkout@")
    # Every later step, the ones that use a token included, runs after it.
    check = steps[1]
    assert check.get("name") == STEP_NAME
    # Nothing can skip it, and its failure stops the job.
    assert "if" not in check
    assert "continue-on-error" not in check


def test_the_checkout_fetches_the_full_history() -> None:
    # Without it there is no origin/main to compare with.
    assert _steps()[0]["with"].get("fetch-depth") == 0


def test_a_commit_on_main_passes(checkout: Checkout) -> None:
    for commit in (checkout.main, checkout.older):
        result = _run_step(checkout.path, commit)
        assert result.returncode == 0, result.stdout + result.stderr


def test_a_commit_on_another_branch_fails(checkout: Checkout) -> None:
    result = _run_step(checkout.path, checkout.elsewhere)
    assert result.returncode == 1
    assert f"::error::The commit {checkout.elsewhere} is not on main." in result.stdout


@pytest.mark.parametrize(
    "ref",
    [
        "refs/tags/main",
        "refs/heads/main",
        "refs/tags/origin/main",
        "refs/heads/origin/main",
    ],
)
def test_a_ref_named_like_main_does_not_pass(checkout: Checkout, ref: str) -> None:
    _git(checkout.path, "update-ref", ref, checkout.elsewhere)
    result = _run_step(checkout.path, checkout.elsewhere)
    assert result.returncode == 1
    assert "is not on main." in result.stdout


def test_a_repository_without_main_fails(checkout: Checkout) -> None:
    _git(checkout.path, "update-ref", "-d", "refs/remotes/origin/main")
    # A look-alike does not stand in for the missing branch.
    _git(checkout.path, "update-ref", "refs/tags/origin/main", checkout.main)
    result = _run_step(checkout.path, checkout.main)
    assert result.returncode != 0
