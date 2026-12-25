"""CI splits the tests into shards and loses none of them (issue #606).

`--shard K/N` (root conftest.py, `config/tests/sharding.py`) runs one part
of the suite. The `test` job in ci.yml is the required check: it must fail
unless every shard and the other checks passed, and it applies the
coverage floor to the combined coverage.
"""

import re
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any

import pytest
import yaml

from config.tests.sharding import parse_shard, shard_of

BASE_DIR = Path(__file__).resolve().parent.parent.parent
CI = BASE_DIR / ".github" / "workflows" / "ci.yml"
SAMPLE = "config/tests/test_supply_chain.py"
NODE_IDS = [f"apps/made_up/tests/test_{n % 7}.py::test_case[{n}]" for n in range(400)]


def _jobs() -> dict[str, Any]:
    jobs: dict[str, Any] = yaml.safe_load(CI.read_text(encoding="utf-8"))["jobs"]
    return jobs


def _runs(job: str) -> list[str]:
    return [step["run"] for step in _jobs()[job]["steps"] if "run" in step]


def _step(job: str, name: str) -> dict[str, Any]:
    (step,) = [step for step in _jobs()[job]["steps"] if step.get("name") == name]
    found: dict[str, Any] = step
    return found


def _action(job: str, action: str) -> dict[str, Any]:
    (step,) = [
        step
        for step in _jobs()[job]["steps"]
        if step.get("uses", "").startswith(f"{action}@")
    ]
    found: dict[str, Any] = step
    return found


def _bash(script: str, cwd: Path, **env: str) -> subprocess.CompletedProcess[str]:
    # GitHub runs a step without `shell:` as `bash -e`.
    return subprocess.run(
        ["bash", "-e", "-c", script],
        cwd=cwd,
        env={"PATH": "/usr/bin:/bin", **env},
        capture_output=True,
        text=True,
        timeout=30,
    )


def _pytest(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "pytest", "--no-cov", "-p", "no:cacheprovider", *args],
        cwd=BASE_DIR,
        capture_output=True,
        text=True,
        timeout=120,
    )


def _collected(*args: str) -> list[str]:
    result = _pytest("--collect-only", "-q", SAMPLE, *args)
    assert result.returncode == 0, result.stdout + result.stderr
    return [line for line in result.stdout.splitlines() if "::" in line]


# The option ---------------------------------------------------------------


@pytest.mark.parametrize("count", [1, 2, 4, 7])
def test_every_shard_gets_tests_and_no_other_number_is_used(count: int) -> None:
    used = {shard_of(node_id, count) for node_id in NODE_IDS}
    assert used == set(range(1, count + 1))


def test_a_test_keeps_its_shard_in_every_process() -> None:
    # crc32, not hash(), which Python seeds differently in each process.
    assert shard_of("123456789", 4) == 0xCBF43926 % 4 + 1


def test_parse_shard_reads_the_number_and_the_count() -> None:
    assert parse_shard("1/4") == (1, 4)
    assert parse_shard("4/4") == (4, 4)


@pytest.mark.parametrize(
    "value", ["", "1", "/", "1/", "/4", "0/4", "5/4", "1/0", "-1/4", "a/4", "1/4/2"]
)
def test_parse_shard_refuses_a_malformed_value(value: str) -> None:
    with pytest.raises(pytest.UsageError, match="--shard"):
        parse_shard(value)


def test_the_shards_together_collect_each_test_once() -> None:
    whole = _collected()
    parts = [_collected("--shard", f"{number}/2") for number in (1, 2)]
    assert all(parts)
    assert sorted(parts[0] + parts[1]) == sorted(whole)
    assert len(set(whole)) == len(whole)


@pytest.mark.parametrize("value", ["5/4", ""])
def test_pytest_stops_on_a_malformed_shard(value: str) -> None:
    result = _pytest("--collect-only", "-q", SAMPLE, f"--shard={value}")
    assert result.returncode == pytest.ExitCode.USAGE_ERROR
    assert "--shard takes K/N" in result.stderr


# The workflow -------------------------------------------------------------


def test_the_matrix_runs_every_shard_of_the_count_the_command_passes() -> None:
    job = _jobs()["test-shard"]
    assert job["strategy"]["fail-fast"] is False
    assert set(job["strategy"]["matrix"]) == {"shard"}
    shards = job["strategy"]["matrix"]["shard"]
    (command,) = [run for run in _runs("test-shard") if "pytest" in run]
    found = re.search(r'--shard "\$SHARD/(\d+)"', command)
    assert found is not None
    assert shards == list(range(1, int(found[1]) + 1))
    (step,) = [step for step in job["steps"] if step.get("run") == command]
    assert step["env"]["SHARD"] == "${{ matrix.shard }}"


def test_the_shard_command_replaces_only_the_coverage_addopts() -> None:
    # The command clears addopts, so an option added there later must be
    # added to the command too.
    pyproject = tomllib.loads((BASE_DIR / "pyproject.toml").read_text("utf-8"))
    addopts = pyproject["tool"]["pytest"]["ini_options"]["addopts"]
    assert addopts == ["--cov", "--cov-report=term-missing"]
    (command,) = [run for run in _runs("test-shard") if "pytest" in run]
    assert command.split() == [
        *("uv", "run", "pytest", "-n", "auto", "--shard", '"$SHARD/6"'),
        "--durations=25",
        *("-o", "addopts=", "--cov", "--cov-report=", "--cov-fail-under=0"),
    ]


def test_each_shard_uploads_its_own_coverage_data() -> None:
    (step,) = [
        step
        for step in _jobs()["test-shard"]["steps"]
        if "pytest" in step.get("run", "")
    ]
    data_file = step["env"]["COVERAGE_FILE"]
    assert data_file == ".coverage.shard-${{ matrix.shard }}"
    upload = _action("test-shard", "actions/upload-artifact")["with"]
    assert upload["name"] == "coverage-shard-${{ matrix.shard }}"
    assert upload["path"] == data_file
    assert upload["if-no-files-found"] == "error"
    # The name starts with a dot, and a rerun uploads the same name again.
    assert upload["include-hidden-files"] is True
    assert upload["overwrite"] is True
    download = _action("test", "actions/download-artifact")["with"]
    assert download == {"pattern": "coverage-shard-*", "merge-multiple": True}


def test_the_test_job_always_runs_and_needs_the_others() -> None:
    job = _jobs()["test"]
    # A skipped required check counts as passing, so this job never skips.
    assert job["name"] == "test"
    assert job["if"] == "always()"
    assert job["needs"] == ["test-checks", "test-shard"]


@pytest.mark.parametrize("name", ["test-checks", "test-shard", "test"])
def test_no_test_job_hides_a_failure(name: str) -> None:
    job = _jobs()[name]
    assert "continue-on-error" not in job
    for step in job["steps"]:
        assert "continue-on-error" not in step
        assert "if" not in step
    if name != "test":
        assert "if" not in job


def test_the_first_step_reads_both_results() -> None:
    step = _jobs()["test"]["steps"][0]
    assert step["env"] == {
        "CHECKS": "${{ needs.test-checks.result }}",
        "SHARDS": "${{ needs.test-shard.result }}",
    }


@pytest.mark.parametrize("shards", ["success", "failure", "cancelled", "skipped", ""])
@pytest.mark.parametrize("checks", ["success", "failure", "cancelled", "skipped", ""])
def test_the_result_check_passes_only_on_two_successes(
    checks: str, shards: str, tmp_path: Path
) -> None:
    script = _jobs()["test"]["steps"][0]["run"]
    result = _bash(script, tmp_path, CHECKS=checks, SHARDS=shards)
    assert (result.returncode == 0) is (checks == shards == "success")


@pytest.mark.parametrize("missing", [None, 1, 6])
def test_a_missing_shard_data_file_fails_the_job(
    missing: int | None, tmp_path: Path
) -> None:
    shards = _jobs()["test-shard"]["strategy"]["matrix"]["shard"]
    for number in shards:
        if number != missing:
            (tmp_path / f".coverage.shard-{number}").write_text("made up")
    script = _step("test", "Require coverage data from every shard")["run"]
    result = _bash(script, tmp_path)
    assert (result.returncode == 0) is (missing is None), result.stderr


def test_the_test_job_applies_the_coverage_floor() -> None:
    runs = _runs("test")
    # `coverage report` reads fail_under from pyproject.toml.
    assert runs[-2:] == ["uv run coverage combine", "uv run coverage report"]
    assert "fail-under" not in "".join(runs)


def test_the_other_checks_still_run() -> None:
    runs = _runs("test-checks")
    for command in (
        "check",
        "makemigrations --check --dry-run",
        "export_openapi_schema --check",
        "export_error_codes --check",
    ):
        assert f"uv run python manage.py {command}" in runs
    assert any(run.endswith("check --deploy --fail-level WARNING") for run in runs)
