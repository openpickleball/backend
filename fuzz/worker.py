"""One fuzz target in its own process, started by ``python -m fuzz``.

``fuzz TARGET FLAG...`` hands libFuzzer its flags and runs the target.
``describe TARGET FILE [whole]`` prints the value a saved input builds.

The settings are the test suite's, with a database address nothing listens
on, so a developer's ``.env`` never gives a target a real service.
"""

import ctypes
import logging
import os
import signal
import sys
from pathlib import Path
from typing import Any, Final

import django

from fuzz import PARSER_MODULES
from fuzz.limits import run_input

_PR_SET_PDEATHSIG: Final = 1
_VALUE_MAX: Final = 4_000
_ENVIRONMENT: Final = {
    "DJANGO_SETTINGS_MODULE": "config.settings_test",
    "DATABASE_URL": "postgres://fuzz@127.0.0.1:9/fuzz",
    "DIRECT_DATABASE_URL": "",
    "SENTRY_DSN": "",
}


def end_with_parent() -> None:
    """Have Linux kill this process when the command that started it ends,
    however it ends."""
    ctypes.CDLL(None).prctl(_PR_SET_PDEATHSIG, signal.SIGKILL)
    # The command may have ended before the line above.
    if os.getppid() != int(os.environ["FUZZ_PARENT_PID"]):
        sys.exit("The fuzz command has ended.")


def _described(value: object, *, whole: bool) -> str:
    text = ascii(value)
    if whole or len(text) <= _VALUE_MAX:
        return text
    left_out = len(text) - _VALUE_MAX
    return f"{text[:_VALUE_MAX]}\n({left_out} more characters: replay it to see them)"


def main(mode: str, name: str, *arguments: str) -> None:
    os.environ.update(_ENVIRONMENT)
    import atheris

    if mode == "describe":
        django.setup()
        from fuzz.targets import TARGETS

        reader = atheris.FuzzedDataProvider(Path(arguments[0]).read_bytes())
        print(_described(TARGETS[name].build(reader), whole="whole" in arguments[1:]))
        return

    end_with_parent()
    with atheris.instrument_imports(include=list(PARSER_MODULES)):
        django.setup()
        from fuzz.targets import TARGETS
    logging.disable(logging.CRITICAL)
    target: Any = TARGETS[name]

    def run(data: bytes) -> None:
        run_input(target.build, target.check, atheris.FuzzedDataProvider(data))

    atheris.Setup([sys.argv[0], *arguments], run)
    atheris.Fuzz()


if __name__ == "__main__":
    main(*sys.argv[1:])
