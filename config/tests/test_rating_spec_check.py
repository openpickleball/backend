"""The check of the recorded rating specs against their tags (#982, ADR 0181).

`scripts/check_rating_spec.py` compares `PUBLISHED_SPECS` with the tags of
openpickleball/rating-spec. These tests never reach GitHub: every answer
from git here is made up.
"""

import re
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts import check_rating_spec as check

BASE_DIR = Path(__file__).resolve().parent.parent.parent
WORKFLOW = BASE_DIR / ".github" / "workflows" / "rating-spec.yml"

COMMIT = "a" * 40
TAG_OBJECT = "b" * 40
OTHER = "c" * 40

ANNOTATED = f"{TAG_OBJECT}\trefs/tags/made-up-1\n{COMMIT}\trefs/tags/made-up-1^{{}}\n"
LIGHTWEIGHT = f"{COMMIT}\trefs/tags/made-up-1\n"

# What git prints for a tag, or the error it ends with.
Answer = str | Exception
# Runs the check on these answers, by tag name, and returns its exit code.
Run = Callable[[dict[str, Answer]], int]


def _failure() -> Exception:
    return subprocess.CalledProcessError(128, "git", stderr="fatal: no answer\n")


@pytest.fixture
def asked() -> list[list[str]]:
    """Every git command the check ran."""
    return []


@pytest.fixture
def waits(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    recorded: list[float] = []
    monkeypatch.setattr("time.sleep", recorded.append)
    return recorded


@pytest.fixture
def run(
    monkeypatch: pytest.MonkeyPatch, asked: list[list[str]], waits: list[float]
) -> Run:
    def run_with(answers: dict[str, Answer]) -> int:
        def git(command: list[str], **options: Any) -> subprocess.CompletedProcess[str]:
            asked.append(command)
            assert options["check"] is True
            assert options["timeout"] > 0
            # git must fail, not wait for a password.
            assert options["env"]["GIT_TERMINAL_PROMPT"] == "0"
            answer = answers[command[-2].removeprefix("refs/tags/")]
            if isinstance(answer, Exception):
                raise answer
            return subprocess.CompletedProcess(command, 0, stdout=answer, stderr="")

        monkeypatch.setattr(subprocess, "run", git)
        specs = {
            name: check.PublishedSpec(COMMIT, "9.9.9", "made-up", "0" * 16)
            for name in answers
        }
        monkeypatch.setattr(check, "PUBLISHED_SPECS", specs)
        return check.main()

    return run_with


@pytest.mark.parametrize("answer", [ANNOTATED, LIGHTWEIGHT])
def test_a_tag_at_the_recorded_commit_passes(
    run: Run,
    asked: list[list[str]],
    capsys: pytest.CaptureFixture[str],
    answer: str,
) -> None:
    assert run({"made-up-1": answer}) == 0
    output = capsys.readouterr()
    assert "made-up-1" in output.out
    assert COMMIT in output.out
    assert output.err == ""
    assert asked == [
        [
            "git",
            "ls-remote",
            "https://github.com/openpickleball/rating-spec",
            "refs/tags/made-up-1",
            "refs/tags/made-up-1^{}",
        ]
    ]


def test_a_missing_tag_fails(run: Run, capsys: pytest.CaptureFixture[str]) -> None:
    assert run({"made-up-1": ""}) == 1
    assert "no tag made-up-1" in capsys.readouterr().err


@pytest.mark.parametrize(
    "answer", [ANNOTATED.replace(COMMIT, OTHER), LIGHTWEIGHT.replace(COMMIT, OTHER)]
)
def test_a_tag_at_another_commit_fails(
    run: Run, capsys: pytest.CaptureFixture[str], answer: str
) -> None:
    assert run({"made-up-1": answer}) == 1
    error = capsys.readouterr().err
    assert OTHER in error
    assert COMMIT in error


@pytest.mark.parametrize(
    "failure",
    [_failure(), subprocess.TimeoutExpired("git", 1), FileNotFoundError("git")],
    ids=["refused", "timeout", "no-git"],
)
def test_tags_it_cannot_read_fail_as_unreadable(
    run: Run,
    asked: list[list[str]],
    waits: list[float],
    capsys: pytest.CaptureFixture[str],
    failure: Exception,
) -> None:
    assert run({"made-up-1": failure}) == 2
    assert "Could not read" in capsys.readouterr().err
    assert len(asked) == 3
    assert len(waits) == 2


def test_it_tries_again_after_a_failure(
    monkeypatch: pytest.MonkeyPatch, waits: list[float]
) -> None:
    answers: list[Answer] = [_failure(), LIGHTWEIGHT]

    def git(command: list[str], **options: Any) -> subprocess.CompletedProcess[str]:
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return subprocess.CompletedProcess(command, 0, stdout=answer, stderr="")

    monkeypatch.setattr(subprocess, "run", git)
    assert check.tag_commit("made-up-1") == COMMIT
    assert len(waits) == 1


@pytest.mark.parametrize("unreadable_first", [True, False])
def test_a_wrong_tag_wins_over_an_unreadable_one_and_both_are_reported(
    run: Run, capsys: pytest.CaptureFixture[str], unreadable_first: bool
) -> None:
    answers: list[tuple[str, Answer]] = [("made-up-1", _failure()), ("made-up-2", "")]
    if not unreadable_first:
        answers.reverse()
    assert run(dict(answers)) == 1
    error = capsys.readouterr().err
    assert "Could not read" in error
    assert "no tag made-up-2" in error


# The workflow -------------------------------------------------------------


def _workflow() -> dict[Any, Any]:
    workflow: dict[Any, Any] = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    return workflow


def test_the_check_runs_daily_on_main_by_hand_and_when_its_files_change() -> None:
    # PyYAML reads the bare key `on` as True.
    triggers = _workflow()[True]

    assert set(triggers) == {"pull_request", "push", "schedule", "workflow_dispatch"}
    # Every push to main, whatever it changes.
    assert triggers["push"] == {"branches": ["main"]}
    (schedule,) = triggers["schedule"]
    assert re.fullmatch(r"\d+ \d+ \* \* \*", schedule["cron"])
    # Other pull requests must not wait on GitHub's tags.
    paths = triggers["pull_request"]["paths"]
    assert set(paths) == {
        "scripts/check_rating_spec.py",
        "config/tests/test_rating_spec_check.py",
        ".github/workflows/rating-spec.yml",
    }
    assert all((BASE_DIR / path).is_file() for path in paths)


def test_the_job_runs_the_check_and_can_fail() -> None:
    (job,) = _workflow()["jobs"].values()
    assert job["name"] == "rating-spec"
    runs = [step for step in job["steps"] if "run" in step]
    assert [step["run"] for step in runs] == ["python3 scripts/check_rating_spec.py"]
    for part in (job, *job["steps"]):
        assert "if" not in part
        assert "continue-on-error" not in part
