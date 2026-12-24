"""Run the fuzz targets: ``uv run --group fuzz python -m fuzz``.

Each target runs in its own process (``fuzz.worker``), all at the same
time. The command fails when any of them finds a crash, an input that
takes too long, or one that takes too much memory, and prints the value
that did it. The input itself is saved under ``var/fuzz/``.
"""

import argparse
import importlib.util
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from types import FrameType
from typing import IO, Final

from fuzz import TARGET_NAMES
from fuzz.limits import INPUT_MEGABYTES, STUCK_SECONDS

BASE_DIR: Final = Path(__file__).resolve().parent.parent
SAVED: Final = "var/fuzz"
# Longer than Django takes to start and libFuzzer to report.
GRACE_SECONDS = 120
# For Django to start and one value to be built.
DESCRIBE_SECONDS = 60
_LIMITS: Final = (
    f"-timeout={STUCK_SECONDS}",
    f"-report_slow_units={STUCK_SECONDS}",
    f"-rss_limit_mb={INPUT_MEGABYTES}",
    "-max_len=4096",
)
_DONE: Final = re.compile(r"^Done (\d+) runs? in ", re.MULTILINE)
_WRITTEN: Final = re.compile(r"Test unit written to (.+)$", re.MULTILINE)


@dataclass(frozen=True)
class _Worker:
    name: str
    process: subprocess.Popen[bytes]
    output: IO[bytes]

    def text(self) -> str:
        self.output.seek(0)
        return self.output.read().decode("utf-8", "replace")


def has_atheris() -> bool:
    return importlib.util.find_spec("atheris") is not None


def worker_command(*arguments: str) -> list[str]:
    return [sys.executable, "-m", "fuzz.worker", *arguments]


def _start(name: str, *flags: str) -> _Worker:
    output = tempfile.TemporaryFile()  # noqa: SIM115 - closed with the worker
    process = subprocess.Popen(  # noqa: S603 - our own module, no shell
        worker_command("fuzz", name, *flags),
        cwd=BASE_DIR,
        stdin=subprocess.DEVNULL,
        stdout=output,
        stderr=subprocess.STDOUT,
        env={**os.environ, "FUZZ_PARENT_PID": str(os.getpid())},
    )
    return _Worker(name, process, output)


def _describe(name: str, saved: str, *, whole: bool = False) -> None:
    """Print the value a saved input builds."""
    try:
        result = subprocess.run(  # noqa: S603 - our own module, no shell
            worker_command("describe", name, saved, *(["whole"] if whole else [])),
            cwd=BASE_DIR,
            capture_output=True,
            text=True,
            errors="replace",
            check=False,
            timeout=DESCRIBE_SECONDS,
        )
    except subprocess.TimeoutExpired:
        print("The value took too long to build, so it is not shown.")
        return
    print(f"The value:\n{result.stdout.strip() or result.stderr.strip()}")


def _run_all(names: Sequence[str], seconds: int) -> int:
    prefix = f"-artifact_prefix={SAVED}"
    workers: list[_Worker] = []
    failed = []
    summary = []
    try:
        for name in names:
            limit = f"-max_total_time={seconds}"
            workers.append(_start(name, limit, *_LIMITS, f"{prefix}/{name}-"))
        deadline = time.monotonic() + seconds + GRACE_SECONDS
        for worker in workers:
            problem = ""
            try:
                code = worker.process.wait(max(0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                worker.process.kill()
                code = worker.process.wait()
                problem = "it did not end in time"
            text = worker.text()
            done = _DONE.search(text)
            runs = int(done[1]) if done else 0
            passed = code == 0 and runs > 0
            print(f"\n== {worker.name} ==")
            if passed:
                print(text.splitlines()[-1])
                summary.append(f"{worker.name}: passed, {runs:,} inputs")
                continue
            print(text)
            for saved in _WRITTEN.findall(text):
                _describe(worker.name, saved)
                print(
                    "Run it again with: uv run --group fuzz python -m fuzz "
                    f"{worker.name} --replay {saved}"
                )
            failed.append(worker.name)
            problem = problem or f"exit code {code}"
            summary.append(f"{worker.name}: FAILED, {problem}")
    finally:
        for worker in workers:
            worker.process.kill()
            worker.process.wait()
            worker.output.close()
    print("\n" + "\n".join(summary))
    return 1 if failed else 0


def _replay(name: str, saved: Path) -> int:
    path = str(saved.resolve())
    # No second copy of a saved input is worth keeping.
    prefix = f"-artifact_prefix={SAVED}/{name}-"
    worker = _start(name, *_LIMITS, prefix, "-exact_artifact_path=/dev/null", path)
    try:
        code = worker.process.wait()
        print(worker.text())
    finally:
        worker.process.kill()
        worker.process.wait()
        worker.output.close()
    _describe(name, path, whole=True)
    print(f"\n{name}: {'passed' if code == 0 else f'FAILED, exit code {code}'}")
    return 0 if code == 0 else 1


def _seconds(text: str) -> int:
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError("must be 1 or more")
    return value


def _arguments(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python -m fuzz", description="Fuzz the parsers that read outside input."
    )
    parser.add_argument(
        "targets",
        nargs="*",
        metavar="target",
        help=f"what to run, all when left out: {', '.join(TARGET_NAMES)}",
    )
    parser.add_argument(
        "--seconds", type=_seconds, default=60, help="how long to run (default 60)"
    )
    parser.add_argument(
        "--replay", type=Path, metavar="FILE", help="run one saved input on one target"
    )
    options = parser.parse_args(argv)
    unknown = sorted(set(options.targets) - set(TARGET_NAMES))
    if unknown:
        parser.error(f"unknown target: {', '.join(unknown)}")
    if options.replay is not None:
        if len(options.targets) != 1:
            parser.error("--replay needs exactly one target")
        if not options.replay.is_file():
            parser.error(f"no such file: {options.replay}")
    return options


def _stop(signum: int, frame: FrameType | None) -> None:
    raise KeyboardInterrupt


def main(argv: Sequence[str] | None = None) -> int:
    options = _arguments(argv)
    if not has_atheris():
        print(
            "Atheris is not installed. Run: uv run --group fuzz python -m fuzz\n"
            "It has builds for Linux on x86_64 only.",
            file=sys.stderr,
        )
        return 2
    (BASE_DIR / SAVED).mkdir(parents=True, exist_ok=True)
    # A shell starts a background command with interrupts ignored.
    before = {
        number: signal.signal(number, _stop)
        for number in (signal.SIGINT, signal.SIGTERM)
    }
    try:
        if options.replay is not None:
            return _replay(options.targets[0], options.replay)
        return _run_all(options.targets or TARGET_NAMES, options.seconds)
    except KeyboardInterrupt:
        print("Interrupted.", file=sys.stderr)
        return 130
    finally:
        for number, handler in before.items():
            signal.signal(number, handler)


if __name__ == "__main__":
    sys.exit(main())
