"""The secret scan's output cannot run GitHub workflow commands (issue #923).

The scan prints text that a pull request controls, such as file names and
.gitleaksignore entries. The runner obeys workflow commands in that text, so
one could hide a line of the log. These tests run the "Scan the history" step
of .github/workflows/secrets.yml with a stand-in for the scan script.
"""

import os
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest
import yaml

WORKFLOW = (
    Path(__file__).resolve().parent.parent.parent / ".github/workflows/secrets.yml"
)
STOP = "::stop-commands::"
# Prints its arguments and a workflow command on stdout, then a line with no
# newline at the end on stderr.
STUB = """\
echo "arguments: $*"
echo "a##[add-mask]zzz.txt"
printf 'last line, on stderr' >&2
exit {status}
"""

type RunStep = Callable[[int], tuple[int, list[str]]]


@pytest.fixture
def run_step(tmp_path: Path) -> RunStep:
    """Run the step with a scan that exits with the given status.

    Returns the step's exit status and its output lines.
    """
    steps = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]["gitleaks"][
        "steps"
    ]
    [step] = [step for step in steps if step.get("name") == "Scan the history"]
    script = tmp_path / "step.sh"
    script.write_text(step["run"], encoding="utf-8")
    stub = tmp_path / "scripts/scan_secrets.sh"
    stub.parent.mkdir()

    def run(status: int) -> tuple[int, list[str]]:
        stub.write_text(STUB.format(status=status), encoding="utf-8")
        result = subprocess.run(
            # The strictest options GitHub runs a bash step with.
            ["bash", "--noprofile", "--norc", "-eo", "pipefail", str(script)],
            cwd=tmp_path,
            env={"PATH": os.environ["PATH"], "RUNNER_TEMP": str(tmp_path)},
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            check=False,
            timeout=60,
        )
        return result.returncode, result.stdout.splitlines()

    return run


def _token(lines: list[str]) -> str:
    assert lines[0].startswith(STOP), lines
    return lines[0].removeprefix(STOP)


def test_the_scan_output_is_between_the_stop_and_resume_commands(
    run_step: RunStep, tmp_path: Path
) -> None:
    _, lines = run_step(0)

    assert lines[-1] == f"::{_token(lines)}::", lines
    between = lines[1:-1]
    assert f"arguments: {tmp_path}/gitleaks HEAD" in between, lines
    assert "a##[add-mask]zzz.txt" in between, lines
    # The scan's last line has no newline, and the resume command still
    # starts a line of its own.
    assert "last line, on stderr" in between, lines


def test_the_token_is_long_and_differs_between_runs(run_step: RunStep) -> None:
    first = _token(run_step(0)[1])
    second = _token(run_step(0)[1])

    assert len(first) >= 32, first
    assert first != second


@pytest.mark.parametrize("status", [0, 1, 3])
def test_commands_resume_and_the_exit_status_is_kept(
    run_step: RunStep, status: int
) -> None:
    returncode, lines = run_step(status)

    assert returncode == status, lines
    assert lines[-1] == f"::{_token(lines)}::", lines
