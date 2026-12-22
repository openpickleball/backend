"""Publish image refuses a commit that is not on main (#492).

The job's guard compares branch names, and a tag push reports the tag's
name as its branch, so the name alone does not prove the commit is on
main. The job checks out main, checks that the commit is a full SHA on
main, and only then checks out the commit. These tests run the steps' own
scripts against throwaway git repositories.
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
SWITCH_NAME = "Check out the commit"
NOT_A_SHA = "::error::The commit is not a full commit SHA."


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


def _run_step(
    repository: Path, commit: str, name: str = STEP_NAME
) -> subprocess.CompletedProcess[str]:
    scripts = [step["run"] for step in _steps() if step.get("name") == name]
    assert len(scripts) == 1, f"publish-image.yml has no step named {name!r}"
    # The command GitHub runs for `shell: bash`.
    return subprocess.run(
        ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", scripts[0]],
        cwd=repository,
        env=_environment() | {"COMMIT": commit},
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )


def _run_steps(repository: Path, commit: str) -> subprocess.CompletedProcess[str]:
    """The check, then the switch, stopping at the first failure as GitHub does."""
    result = _run_step(repository, commit)
    if result.returncode != 0:
        return result
    return _run_step(repository, commit, SWITCH_NAME)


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


@pytest.fixture
def on_main(checkout: Checkout) -> Checkout:
    """As actions/checkout leaves it with ref refs/heads/main: main checked out."""
    _git(checkout.path, "switch", "--quiet", "--create", "main", checkout.main)
    return checkout


def _head(repository: Path) -> str:
    return _git(repository, "rev-parse", "HEAD")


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


@pytest.mark.parametrize(
    "commit",
    ["", "main", "HEAD", "--help", "short", "upper", "newline"],
)
def test_a_commit_that_is_not_a_full_sha_fails(checkout: Checkout, commit: str) -> None:
    commit = {
        "short": checkout.main[:12],
        "upper": checkout.main.upper(),
        "newline": f"{checkout.main}\n",
    }.get(commit, commit)
    _git(checkout.path, "update-ref", "refs/tags/main", checkout.main)
    result = _run_step(checkout.path, commit)
    assert result.returncode == 1
    assert NOT_A_SHA in result.stdout


def test_the_commit_is_checked_out_right_after_the_check() -> None:
    steps = _steps()
    switch = steps[2]
    assert switch.get("name") == SWITCH_NAME
    # Nothing can skip it, and its failure stops the job.
    assert "if" not in switch
    assert "continue-on-error" not in switch
    assert "uses" not in switch


def test_no_step_before_the_switch_uses_a_token() -> None:
    steps = _steps()
    for step in steps[:3]:
        text = yaml.safe_dump(step)
        assert "token" not in text
        assert "login" not in text
        assert "secrets." not in text


def test_the_checkout_is_main() -> None:
    checkout = _steps()[0]
    assert checkout["with"]["ref"] == "refs/heads/main"
    assert checkout["with"]["persist-credentials"] is False


def test_an_older_commit_on_main_is_checked_out(on_main: Checkout) -> None:
    result = _run_steps(on_main.path, on_main.older)
    assert result.returncode == 0, result.stdout + result.stderr
    assert _head(on_main.path) == on_main.older


def test_mains_tip_is_checked_out(on_main: Checkout) -> None:
    result = _run_steps(on_main.path, on_main.main)
    assert result.returncode == 0, result.stdout + result.stderr
    assert _head(on_main.path) == on_main.main


def test_a_commit_not_on_main_is_never_checked_out(on_main: Checkout) -> None:
    result = _run_steps(on_main.path, on_main.elsewhere)
    assert result.returncode == 1
    assert f"::error::The commit {on_main.elsewhere} is not on main." in result.stdout
    assert _head(on_main.path) == on_main.main


def test_a_tag_named_main_is_never_checked_out(on_main: Checkout) -> None:
    _git(on_main.path, "tag", "main", on_main.elsewhere)
    result = _run_steps(on_main.path, "main")
    assert result.returncode == 1
    assert NOT_A_SHA in result.stdout
    assert _head(on_main.path) == on_main.main


def test_the_switch_fails_for_a_missing_commit(on_main: Checkout) -> None:
    result = _run_step(on_main.path, "0" * 40, SWITCH_NAME)
    assert result.returncode != 0
    assert _head(on_main.path) == on_main.main
