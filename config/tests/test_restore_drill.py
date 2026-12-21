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


def _empty(target: drill.Target) -> drill.Inspection:
    return drill.Inspection(tables=0, app_sessions=0)


def _not_empty(target: drill.Target) -> drill.Inspection:
    return drill.Inspection(tables=3, app_sessions=0)


def _with_app_sessions(target: drill.Target) -> drill.Inspection:
    return drill.Inspection(tables=0, app_sessions=2)


def _main(
    argv: list[str],
    popen: FakePopen,
    tables: Any = _empty,
    environ: dict[str, str] | None = None,
    production_spec: Path | None = None,
) -> tuple[int, str]:
    out = io.StringIO()
    extra = {} if production_spec is None else {"production_spec": production_spec}
    with redirect_stdout(out), redirect_stderr(out):
        code = drill.main(
            argv,
            environ=ENVIRON if environ is None else environ,
            popen=popen,
            inspect=tables,
            **extra,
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
def test_the_inspection_reads_a_real_database() -> None:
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

    inspection = drill.inspect_target(target)

    assert inspection.tables > 0
    # The test database has no session from the app's or the backup's user.
    assert inspection.app_sessions == 0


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


# Production guards (#67): the drill must never restore into or check
# production. Checks a, b, and c run before any connection.

PRODUCTION_SPEC = """\
databases:
  - engine: PG
    name: db
    production: true
    cluster_name: open-main-db
  - engine: VALKEY
    cluster_name: "open-main-cache"
"""


@pytest.fixture
def spec(tmp_path: Path) -> Path:
    path = tmp_path / "production.yaml"
    path.write_text(PRODUCTION_SPEC)
    return path


def _remote(host: str, port: int = 25060) -> dict[str, str]:
    return {
        "RESTORE_DATABASE_URL": (
            f"postgresql://open:{PASSWORD}@{host}:{port}/open"
            f"?sslmode=verify-full&sslrootcert={CA_FILE}"
        ),
        "PATH": "/usr/bin",
    }


def _refused_before_connecting(
    argv: list[str], environ: dict[str, str], spec: Path
) -> str:
    inspected: list[str] = []

    def inspect(target: drill.Target) -> drill.Inspection:
        inspected.append(target.host)
        return drill.Inspection(tables=0, app_sessions=0)

    popen = FakePopen()
    code, out = _main(
        argv, popen, tables=inspect, environ=environ, production_spec=spec
    )

    assert code == 1
    assert inspected == []
    assert popen.calls == []
    assert PASSWORD not in out
    assert "postgresql://" not in out
    return out


def test_the_cluster_names_come_from_the_production_spec(spec: Path) -> None:
    assert drill.production_cluster_names(spec) == ["open-main-db", "open-main-cache"]


def test_a_missing_production_spec_has_no_cluster_names(tmp_path: Path) -> None:
    assert drill.production_cluster_names(tmp_path / "missing.yaml") == []


def test_the_repository_spec_names_production_clusters() -> None:
    assert drill.production_cluster_names(drill.BASE_DIR / ".do" / "production.yaml")


@pytest.mark.parametrize("command", ["restore", "check"])
@pytest.mark.parametrize(
    "host",
    [
        "open-main-db-do-user-1-0.b.db.ondigitalocean.com",
        "private-open-main-db-do-user-1-0.b.db.ondigitalocean.com",
        "OPEN-MAIN-DB-do-user-1-0.b.db.ondigitalocean.com",
        "open-main-db.example.org",
    ],
)
def test_a_production_cluster_host_is_refused_before_connecting(
    command: str, host: str, spec: Path, dump: Path, identity: Path
) -> None:
    argv = ["restore", "--identity", str(identity), str(dump)]
    out = _refused_before_connecting(
        argv if command == "restore" else ["check"], _remote(host), spec
    )

    assert "production" in out
    assert host.lower() not in out.lower()


def test_a_cluster_whose_name_only_starts_alike_is_accepted(spec: Path) -> None:
    # open-main-dbx is another cluster: only "open-main-db" or
    # "open-main-db-..." is production's.
    target = drill.target_from(_remote("open-main-dbx-do-user-1-0.b.example.org"))

    drill.refuse_production_target(target, drill.production_cluster_names(spec))


@pytest.mark.parametrize("command", ["restore", "check"])
@pytest.mark.parametrize(
    "host",
    [
        "db.production.example.org",
        "open-prod-restore.example.org",
        "open_prod.example.org",
        "PRODUCTION.example.org",
    ],
)
def test_a_host_that_says_production_is_refused_before_connecting(
    command: str, host: str, spec: Path, dump: Path, identity: Path
) -> None:
    argv = ["restore", "--identity", str(identity), str(dump)]
    out = _refused_before_connecting(
        argv if command == "restore" else ["check"], _remote(host), spec
    )

    assert "production" in out
    assert host.lower() not in out.lower()


@pytest.mark.parametrize(
    "host",
    ["products.example.org", "reproduction.example.org", "open-restore-20270120"],
)
def test_a_host_that_only_contains_prod_is_accepted(host: str) -> None:
    target = drill.target_from(_remote(host))

    drill.refuse_production_target(target, [])


@pytest.mark.parametrize("command", ["restore", "check"])
def test_the_connection_pool_port_is_refused_before_connecting(
    command: str, spec: Path, dump: Path, identity: Path
) -> None:
    argv = ["restore", "--identity", str(identity), str(dump)]
    out = _refused_before_connecting(
        argv if command == "restore" else ["check"],
        _remote("open-restore-20270120.example.org", port=25061),
        spec,
    )

    assert "25061" in out
    assert "directly" in out


@pytest.mark.parametrize("command", ["restore", "check"])
def test_a_target_with_app_sessions_is_refused(
    command: str, spec: Path, dump: Path, identity: Path
) -> None:
    popen = FakePopen()
    argv = ["restore", "--identity", str(identity), str(dump)]

    code, out = _main(
        argv if command == "restore" else ["check"],
        popen,
        tables=_with_app_sessions,
        production_spec=spec,
    )

    assert code == 1
    assert (
        "the target has sessions from the app or the backup job: it looks like "
        "production"
    ) in out
    assert popen.calls == []
    assert PASSWORD not in out


def test_check_inspects_the_target_before_the_checks(spec: Path) -> None:
    inspected: list[str] = []

    def inspect(target: drill.Target) -> drill.Inspection:
        inspected.append(target.host)
        return drill.Inspection(tables=40, app_sessions=0)

    popen = FakePopen()
    code, out = _main(["check"], popen, tables=inspect, production_spec=spec)

    assert code == 0, out
    assert inspected == ["restore.example.org"]
    assert len(popen.calls) == 1


def test_a_loopback_target_passes_the_production_guards(spec: Path) -> None:
    popen = FakePopen()
    environ = {
        "RESTORE_DATABASE_URL": "postgresql://open:pw@127.0.0.1:5433/open_restore",
        "PATH": "/usr/bin",
    }

    code, out = _main(["check"], popen, environ=environ, production_spec=spec)

    assert code == 0, out
