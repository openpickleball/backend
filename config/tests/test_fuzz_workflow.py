"""The Fuzz workflow runs the targets when a parser changes (#401).

``test_supply_chain.py`` checks every workflow's action pins, permissions,
and locked installs, this one's included.
"""

import re
import tomllib
from pathlib import Path
from typing import Any

import pytest
import yaml

from fuzz import PARSER_MODULES

BASE_DIR = Path(__file__).resolve().parent.parent.parent
WORKFLOW = BASE_DIR / ".github" / "workflows" / "fuzz.yml"


@pytest.fixture(scope="module")
def workflow() -> dict[Any, Any]:
    data = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


@pytest.fixture(scope="module")
def paths(workflow: dict[Any, Any]) -> list[str]:
    # PyYAML reads the bare key `on` as True.
    found = workflow[True]["pull_request"]["paths"]
    assert isinstance(found, list)
    return found


@pytest.fixture(scope="module")
def job(workflow: dict[Any, Any]) -> dict[str, Any]:
    (found,) = workflow["jobs"].values()
    assert isinstance(found, dict)
    return found


def _runs(job: dict[str, Any]) -> list[str]:
    return [step["run"] for step in job["steps"] if "run" in step]


def test_it_runs_on_pull_requests_weekly_and_by_hand(workflow: dict[Any, Any]) -> None:
    triggers = workflow[True]

    assert set(triggers) == {"pull_request", "schedule", "workflow_dispatch"}
    (schedule,) = triggers["schedule"]
    assert re.fullmatch(r"\d+ \d+ \* \* \d", schedule["cron"])


def test_every_path_in_the_filter_exists(paths: list[str]) -> None:
    for path in paths:
        assert (BASE_DIR / path.removesuffix("/**")).exists(), path


def test_a_change_to_anything_it_runs_starts_it(paths: list[str]) -> None:
    parsers = {f"{module.replace('.', '/')}.py" for module in PARSER_MODULES}

    assert parsers <= set(paths)
    assert {"fuzz/**", "uv.lock", ".github/workflows/fuzz.yml"} <= set(paths)


def test_it_only_reads_and_cannot_hide_a_failure(
    workflow: dict[Any, Any], job: dict[str, Any]
) -> None:
    assert workflow["permissions"] == {"contents": "read"}
    assert "permissions" not in job
    assert "secrets." not in WORKFLOW.read_text(encoding="utf-8")
    for part in (job, *job["steps"]):
        assert "continue-on-error" not in part


def test_it_installs_the_locked_group_and_runs_every_target(
    job: dict[str, Any],
) -> None:
    runs = _runs(job)

    assert "uv sync --locked --group fuzz" in runs
    assert runs[-1] == 'uv run --group fuzz python -m fuzz --seconds "$FUZZ_SECONDS"'
    # A value reaches a script through env, never inside it.
    assert not any("${{" in run for run in runs)


def test_it_keeps_the_failing_input(job: dict[str, Any]) -> None:
    upload = job["steps"][-1]

    assert upload["uses"].startswith("actions/upload-artifact@")
    assert upload["if"] == "failure()"
    assert upload["with"]["path"] == "var/fuzz/"


def test_a_plain_install_leaves_atheris_out() -> None:
    project = tomllib.loads((BASE_DIR / "pyproject.toml").read_text(encoding="utf-8"))
    lock = tomllib.loads((BASE_DIR / "uv.lock").read_text(encoding="utf-8"))

    groups = project["dependency-groups"]
    assert [name for name, needs in groups.items() if "atheris" in str(needs)] == [
        "fuzz"
    ]
    assert "atheris" not in str(project["project"])
    # uv installs only the dev group unless this setting names another.
    assert "fuzz" not in project.get("tool", {}).get("uv", {}).get("default-groups", [])
    assert "atheris" in {package["name"] for package in lock["package"]}
