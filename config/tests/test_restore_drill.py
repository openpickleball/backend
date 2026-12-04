"""Tests for scripts/restore_drill.py, the restore drill (#67, ADR 0089).

`restore` loads an off-platform dump into an empty database and checks
it; `check` only checks a database restored another way. The processes
are faked here, and the non-empty refusal runs against the test database.
"""

import io
from collections.abc import Sequence
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import IO, Any

import pytest
from django.db import connection

from scripts import restore_drill as drill

PASSWORD = "not-a-real-restore-pw-MARKER"
# Any existing file: the drill checks that sslrootcert exists, and the
# fakes never read it.
CA_FILE = str(Path(__file__).resolve())
URL = (
    f"postgresql://open:{PASSWORD}@restore.example.org:25060/open"
    f"?sslmode=verify-full&sslrootcert={CA_FILE}"
)
ENVIRON = {"RESTORE_DATABASE_URL": URL, "PATH": "/usr/bin", "HOME": "/h"}


class FakeProcess:
    def __init__(self, code: int, stdout: IO[bytes] | None = None) -> None:
        self.code = code
        self.stdout = stdout

    def wait(self, timeout: float | None = None) -> int:
        return self.code


class FakePopen:
    def __init__(self, codes: dict[str, int] | None = None) -> None:
        self.codes = codes or {}
        self.calls: list[tuple[list[str], dict[str, Any]]] = []

    def __call__(self, args: Sequence[str], **kwargs: Any) -> FakeProcess:
        command = list(args)
        self.calls.append((command, kwargs))
        name = Path(command[0]).name if command[0] != drill.PYTHON else "manage.py"
        stdout = io.BytesIO(b"") if kwargs.get("stdout") is not None else None
        return FakeProcess(self.codes.get(name, 0), stdout)


def _empty(target: drill.Target) -> int:
    return 0


def _not_empty(target: drill.Target) -> int:
    return 3


def _main(
    argv: list[str],
    popen: FakePopen,
    tables: Any = _empty,
    environ: dict[str, str] | None = None,
) -> tuple[int, str]:
    out = io.StringIO()
    with redirect_stdout(out), redirect_stderr(out):
        code = drill.main(
            argv,
            environ=ENVIRON if environ is None else environ,
            popen=popen,
            count_tables=tables,
        )
    return code, out.getvalue()


@pytest.fixture
def dump(tmp_path: Path) -> Path:
    path = tmp_path / "open-20261203T020304Z.dump.age"
    path.write_bytes(b"age-encryption.org/v1\nmade-up")
    return path


@pytest.fixture
def identity(tmp_path: Path) -> Path:
    path = tmp_path / "identity.txt"
    path.write_text("made-up identity\n")
    return path


def test_restore_decrypts_into_pg_restore_then_checks(
    dump: Path, identity: Path
) -> None:
    popen = FakePopen()

    code, out = _main(
        [
            "restore",
            "--identity",
            str(identity),
            "--nonempty",
            "accounts_user",
            str(dump),
        ],
        popen,
    )

    assert code == 0, out
    (age, age_kwargs), (restore, restore_kwargs), (check, check_kwargs) = popen.calls
    assert age == ["age", "--decrypt", "--identity", str(identity), str(dump)]
    assert restore == [
        "pg_restore",
        "--no-owner",
        "--no-privileges",
        "--exit-on-error",
        "--single-transaction",
        "--dbname=open",
    ]
    assert restore_kwargs["stdin"] is not None
    env = restore_kwargs["env"]
    assert env["PGHOST"] == "restore.example.org"
    assert env["PGPORT"] == "25060"
    assert env["PGUSER"] == "open"
    assert env["PGPASSWORD"] == PASSWORD
    assert env["PGSSLMODE"] == "verify-full"
    assert env["PGSSLROOTCERT"] == CA_FILE
    assert "PGPASSWORD" not in age_kwargs["env"]
    assert check == [
        drill.PYTHON,
        "manage.py",
        "check_restore",
        "--nonempty",
        "accounts_user",
    ]
    assert check_kwargs["env"]["DATABASE_URL"] == URL
    assert check_kwargs["env"]["DIRECT_DATABASE_URL"] == ""
    assert check_kwargs["env"]["DATABASE_POOLED"] == ""
    for command, _ in popen.calls:
        assert all(PASSWORD not in part for part in command)
    assert "total" in out
    assert "restore" in out
    assert "check" in out
    assert PASSWORD not in out


def test_restore_takes_a_plain_custom_format_dump(tmp_path: Path) -> None:
    plain = tmp_path / "open.dump"
    plain.write_bytes(b"PGDMPmade-up")
    popen = FakePopen()

    code, _ = _main(["restore", str(plain)], popen)

    assert code == 0
    (restore, kwargs), _check = popen.calls
    assert restore[0] == "pg_restore"
    assert restore[-1] == str(plain)
    assert kwargs.get("stdin") is None


def test_an_encrypted_dump_needs_an_identity(dump: Path) -> None:
    popen = FakePopen()

    code, out = _main(["restore", str(dump)], popen)

    assert code == 1
    assert "--identity" in out
    assert popen.calls == []


def test_restore_refuses_a_target_that_has_tables(dump: Path, identity: Path) -> None:
    popen = FakePopen()

    code, out = _main(
        ["restore", "--identity", str(identity), str(dump)], popen, tables=_not_empty
    )

    assert code == 1
    assert "not empty" in out
    assert popen.calls == []


@pytest.mark.django_db
def test_the_table_count_reads_a_real_database() -> None:
    settings = connection.settings_dict
    target = drill.Target(
        host=settings["HOST"] or "localhost",
        port=int(settings["PORT"] or 5432),
        user=settings["USER"],
        password=settings["PASSWORD"],
        name=settings["NAME"],
        options={},
        url="unused",
    )

    assert drill.count_public_tables(target) > 0


@pytest.mark.parametrize(("name", "code"), [("age", 1), ("pg_restore", 1)])
def test_a_failed_restore_step_stops_before_the_check(
    dump: Path, identity: Path, name: str, code: int
) -> None:
    popen = FakePopen({name: code})

    result, out = _main(["restore", "--identity", str(identity), str(dump)], popen)

    assert result == 1
    assert [call[0][0] for call in popen.calls] == ["age", "pg_restore"]
    assert "failed" in out


def test_a_failed_check_fails_the_drill(dump: Path, identity: Path) -> None:
    popen = FakePopen({"manage.py": 1})

    code, out = _main(["restore", "--identity", str(identity), str(dump)], popen)

    assert code == 1
    assert "check" in out


def test_check_runs_only_the_checks() -> None:
    popen = FakePopen()

    code, out = _main(["check", "--nonempty", "audit_auditevent"], popen)

    assert code == 0
    ((check, kwargs),) = popen.calls
    assert check[2:] == ["check_restore", "--nonempty", "audit_auditevent"]
    assert kwargs["env"]["DATABASE_URL"] == URL
    assert "total" in out


@pytest.mark.parametrize(
    "url",
    [
        "",
        "mysql://open:pw@restore.example.org/open",
        "postgresql://open:pw@/open",
        "postgresql://open:pw@restore.example.org/",
        "postgresql://open:pw@restore.example.org/open?host=elsewhere.example.org",
        "postgresql://open:pw@restore.example.org/open?sslmode=disable",
    ],
)
def test_a_bad_target_url_is_refused_without_its_value(url: str) -> None:
    popen = FakePopen()

    code, out = _main(
        ["check"], popen, environ={"RESTORE_DATABASE_URL": url, "PATH": "/usr/bin"}
    )

    assert code == 1
    assert "RESTORE_DATABASE_URL" in out
    assert "restore.example.org" not in out
    assert popen.calls == []


def test_a_local_target_may_skip_tls() -> None:
    target = drill.target_from(
        {"RESTORE_DATABASE_URL": "postgresql://open:pw@localhost:5433/open_restore"}
    )

    assert (target.host, target.port, target.name) == (
        "localhost",
        5433,
        "open_restore",
    )
    assert target.options == {}
