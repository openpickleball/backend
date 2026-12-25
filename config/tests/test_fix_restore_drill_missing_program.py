"""A missing program is named, not reported as a failure to reach the target.

popen raises FileNotFoundError when age, pg_restore, or Python is not on
PATH. The drill reported that as "OSError while reaching the target",
which sends the operator to the network instead of their PATH (#67).
"""

import io
from collections.abc import Sequence
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Any

import pytest

from config.tests.test_restore_drill import ENVIRON, FakePopen, FakeProcess
from scripts import restore_drill as drill


class Missing(FakePopen):
    def __init__(self, program: str) -> None:
        super().__init__()
        self.program = program

    def __call__(self, args: Sequence[str], **kwargs: Any) -> FakeProcess:
        if args[0] == self.program:
            raise FileNotFoundError(2, "No such file or directory", args[0])
        return super().__call__(args, **kwargs)


@pytest.mark.parametrize("program", ["age", "pg_restore"])
def test_a_missing_program_is_named(tmp_path: Path, program: str) -> None:
    dump = tmp_path / "open.dump.age"
    dump.write_bytes(b"age-encryption.org/v1\nmade-up")
    identity = tmp_path / "identity.txt"
    identity.write_text("made-up\n")
    out = io.StringIO()

    with redirect_stdout(out), redirect_stderr(out):
        code = drill.main(
            ["restore", "--identity", str(identity), str(dump)],
            environ=ENVIRON,
            popen=Missing(program),
            inspect=lambda target: drill.Inspection(tables=0, app_sessions=0),
        )

    assert code == 1
    assert f"{program} was not found" in out.getvalue()
    assert "while reaching the target" not in out.getvalue()
