"""A relative sslrootcert means the same file to every step (#67).

psycopg and pg_restore read a relative sslrootcert against the
operator's working directory, but check_restore runs with BASE_DIR as
its working directory, so it read another path. The drill now makes the
path absolute against the working directory it was started in, and
refuses one that does not exist, naming the option, not the path.
"""

import io
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import pytest

from config.tests.test_restore_drill import FakePopen
from scripts import restore_drill as drill

REMOTE = "postgresql://open:pw@restore.example.org:25060/open"


def test_a_relative_root_certificate_is_made_absolute(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "ca.pem").write_text("made-up\n")
    monkeypatch.chdir(tmp_path)

    target = drill.target_from(
        {"RESTORE_DATABASE_URL": f"{REMOTE}?sslmode=verify-full&sslrootcert=ca.pem"}
    )

    absolute = str(tmp_path / "ca.pem")
    assert target.options["sslrootcert"] == absolute
    assert f"sslrootcert={absolute}" in target.url
    assert drill.pg_environment(target, {})["PGSSLROOTCERT"] == absolute


def test_the_check_gets_the_absolute_root_certificate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "ca.pem").write_text("made-up\n")
    monkeypatch.chdir(tmp_path)
    popen = FakePopen()
    out = io.StringIO()

    with redirect_stdout(out), redirect_stderr(out):
        code = drill.main(
            ["check"],
            environ={
                "RESTORE_DATABASE_URL": f"{REMOTE}?sslmode=verify-full&sslrootcert=ca.pem"
            },
            popen=popen,
            inspect=lambda target: drill.Inspection(tables=0, app_sessions=0),
        )

    assert code == 0
    ((_, kwargs),) = popen.calls
    assert f"sslrootcert={tmp_path / 'ca.pem'}" in kwargs["env"]["DATABASE_URL"]


def test_a_missing_root_certificate_is_refused_by_option_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    popen = FakePopen()
    out = io.StringIO()

    with redirect_stdout(out), redirect_stderr(out):
        code = drill.main(
            ["check"],
            environ={
                "RESTORE_DATABASE_URL": (
                    f"{REMOTE}?sslmode=verify-full&sslrootcert=missing-made-up.pem"
                )
            },
            popen=popen,
            inspect=lambda target: drill.Inspection(tables=0, app_sessions=0),
        )

    assert code == 1
    assert "sslrootcert" in out.getvalue()
    assert "missing-made-up" not in out.getvalue()
    assert popen.calls == []
