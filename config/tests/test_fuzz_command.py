"""The fuzz command reports what its workers find (#401).

These tests run the command with stand-in workers, small Python programs
that print what libFuzzer prints, since Atheris is not installed here.
"""

import importlib.util
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from fuzz import TARGET_NAMES
from fuzz import __main__ as command
from fuzz.limits import INPUT_SECONDS, STUCK_SECONDS

BASE_DIR = Path(__file__).resolve().parent.parent.parent
DONE = "import sys; print('Done 1234 runs in 2 second(s)')"
CRASH = (
    "import sys; print('made-up traceback'); "
    "print('Test unit written to var/fuzz/email-crash-abc'); sys.exit(77)"
)
DESCRIBE = "print('EmailInput(raw=made-up)')"


@pytest.fixture
def _atheris_installed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(command, "has_atheris", lambda: True)


def _use_workers(monkeypatch: pytest.MonkeyPatch, **programs: str) -> list[list[str]]:
    """Run ``programs`` by target in place of the real workers, and the one
    named ``describe`` to print a value; return the arguments of each worker
    started."""
    started: list[list[str]] = []

    def worker_command(*arguments: str) -> list[str]:
        started.append(list(arguments))
        mode, name, *_ = arguments
        if mode == "describe":
            program = programs.get("describe", DESCRIBE)
        else:
            program = programs.get(name, DONE)
        return [sys.executable, "-c", program]

    monkeypatch.setattr(command, "worker_command", worker_command)
    return started


@pytest.mark.usefixtures("_atheris_installed")
def test_every_target_runs_for_the_time_limit(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    started = _use_workers(monkeypatch)

    assert command.main(["--seconds", "7"]) == 0

    assert [arguments[1] for arguments in started] == list(TARGET_NAMES)
    assert all("-max_total_time=7" in arguments for arguments in started)
    assert capsys.readouterr().out.count("passed, 1,234 inputs") == len(TARGET_NAMES)


@pytest.mark.usefixtures("_atheris_installed")
def test_a_finding_fails_the_run_and_prints_the_value(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    started = _use_workers(monkeypatch, email=CRASH)

    assert command.main([]) == 1

    out = capsys.readouterr().out
    assert "made-up traceback" in out
    assert "EmailInput(raw=made-up)" in out
    assert "--replay var/fuzz/email-crash-abc" in out
    assert "email: FAILED" in out
    assert out.count("passed, ") == len(TARGET_NAMES) - 1
    assert started[-1][:3] == ["describe", "email", "var/fuzz/email-crash-abc"]


@pytest.mark.usefixtures("_atheris_installed")
@pytest.mark.parametrize(
    "program",
    [
        pytest.param("import sys; sys.exit(1)", id="error"),
        pytest.param("print('nothing ran')", id="no result"),
        pytest.param("print('Done 0 runs in 2 second(s)')", id="no input"),
    ],
)
def test_a_worker_that_did_not_fuzz_fails_the_run(
    monkeypatch: pytest.MonkeyPatch, program: str
) -> None:
    _use_workers(monkeypatch, url=program)

    assert command.main(["url"]) == 1


@pytest.mark.usefixtures("_atheris_installed")
def test_a_worker_that_never_ends_is_stopped(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(command, "GRACE_SECONDS", 0)
    _use_workers(monkeypatch, url="import time; time.sleep(60)")
    started = time.monotonic()

    assert command.main(["url", "--seconds", "1"]) == 1

    assert time.monotonic() - started < 30
    assert "did not end in time" in capsys.readouterr().out


@pytest.mark.usefixtures("_atheris_installed")
def test_a_value_that_takes_too_long_to_build_does_not_hold_the_command(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(command, "DESCRIBE_SECONDS", 1, raising=False)
    stuck = "import time; time.sleep(20)"
    _use_workers(monkeypatch, describe=stuck, email=CRASH)
    started = time.monotonic()

    assert command.main(["email"]) == 1

    assert time.monotonic() - started < 15
    out = capsys.readouterr().out
    assert "took too long to build" in out
    assert "email: FAILED" in out


def test_an_input_that_ends_is_judged_before_libfuzzer_gives_up() -> None:
    assert INPUT_SECONDS * 2 <= STUCK_SECONDS < command.GRACE_SECONDS


@pytest.mark.usefixtures("_atheris_installed")
@pytest.mark.parametrize(("program", "code"), [("print('fine')", 0), (CRASH, 1)])
def test_a_saved_input_is_replayed_on_its_target(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, program: str, code: int
) -> None:
    saved = tmp_path / "saved"
    saved.write_bytes(b"made-up")
    started = _use_workers(monkeypatch, email=program)

    assert command.main(["email", "--replay", str(saved)]) == code

    assert started[0][:2] == ["fuzz", "email"]
    assert started[0][-1] == str(saved)
    assert [arguments[0] for arguments in started] == ["fuzz", "describe"]


@pytest.mark.usefixtures("_atheris_installed")
@pytest.mark.parametrize(
    "arguments",
    [
        ["nothing"],
        ["--seconds", "0"],
        ["--replay", "pyproject.toml"],
        ["email", "url", "--replay", "pyproject.toml"],
        ["email", "--replay", "no-such-file"],
    ],
)
def test_wrong_arguments_are_refused(arguments: list[str]) -> None:
    with pytest.raises(SystemExit) as stopped:
        command.main(arguments)

    assert stopped.value.code == 2


def test_without_atheris_the_command_says_how_to_run_it(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(command, "has_atheris", lambda: False)

    assert command.main([]) == 2

    assert "uv run --group fuzz python -m fuzz" in capsys.readouterr().err


def _alive(pid: int) -> bool:
    status = Path(f"/proc/{pid}/stat")
    try:
        return status.read_text().rsplit(")", 1)[1].split()[0] != "Z"
    except (FileNotFoundError, ProcessLookupError):
        return False


@pytest.mark.skipif(sys.platform != "linux", reason="Atheris runs on Linux only")
@pytest.mark.parametrize("sent", [signal.SIGINT, signal.SIGTERM, signal.SIGKILL])
def test_a_worker_ends_with_the_command(sent: signal.Signals, tmp_path: Path) -> None:
    pid_file = tmp_path / "pid"
    worker = (
        "import os, pathlib, time; from fuzz import worker; "
        "worker.end_with_parent(); "
        f"path = pathlib.Path({str(pid_file)!r}); "
        "path.with_suffix('.new').write_text(str(os.getpid())); "
        "path.with_suffix('.new').rename(path); time.sleep(120)"
    )
    parent = (
        "import sys; from fuzz import __main__ as command; "
        "command.has_atheris = lambda: True; "
        f"command.worker_command = lambda *a: [sys.executable, '-c', {worker!r}]; "
        "sys.exit(command.main(['url']))"
    )
    process = subprocess.Popen(
        [sys.executable, "-c", parent],
        cwd=BASE_DIR,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env={**os.environ, "PYTHONPATH": str(BASE_DIR)},
    )
    try:
        deadline = time.monotonic() + 60
        while not pid_file.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        pid = int(pid_file.read_text())
        assert _alive(pid)

        process.send_signal(sent)

        assert process.wait(timeout=60) != 0
        while _alive(pid) and time.monotonic() < deadline:
            time.sleep(0.05)
        assert not _alive(pid)
    finally:
        process.kill()
        process.wait()


def test_atheris_is_looked_up_without_importing_it() -> None:
    installed = importlib.util.find_spec("atheris") is not None

    assert command.has_atheris() is installed
    assert "atheris" not in sys.modules
