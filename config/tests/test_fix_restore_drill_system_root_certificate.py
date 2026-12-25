"""sslrootcert=system is passed through unchanged (#67).

libpq 16 and later read sslrootcert=system as "use the system's CA
store". The drill made it <cwd>/system and refused it as naming no file.
"""

import io
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import pytest

from config.tests.test_restore_drill import FakePopen
from scripts import restore_drill as drill

URL = (
    "postgresql://open:pw@restore.example.org:25060/open"
    "?sslmode=verify-full&sslrootcert=system"
)


def test_system_is_kept_as_is(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)

    target = drill.target_from({"RESTORE_DATABASE_URL": URL})

    assert target.options["sslrootcert"] == "system"
    assert target.url == URL


def test_system_passes_the_file_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    popen = FakePopen()
    out = io.StringIO()

    with redirect_stdout(out), redirect_stderr(out):
        code = drill.main(
            ["check"],
            environ={"RESTORE_DATABASE_URL": URL},
            popen=popen,
            inspect=lambda target: drill.Inspection(tables=0, app_sessions=0),
        )

    assert code == 0, out.getvalue()
    ((_, kwargs),) = popen.calls
    assert kwargs["env"]["DATABASE_URL"] == URL
