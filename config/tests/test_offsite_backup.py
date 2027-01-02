"""Tests for scripts/offsite_backup.py, the off-platform backup job (#67).

The job runs in its own DigitalOcean team (ADR 0089). It reads
production as the read-only backup user over verified TLS, pipes pg_dump
straight into age, and uploads the encrypted file with a SigV4-signed
PUT. These tests fake the processes and the HTTPS connection; the live
drive in the pull request ran it against real containers.
"""

import ast
import datetime as dt
import hashlib
import io
import logging
import os
import stat
import subprocess
import sys
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import IO, Any

import pytest

from scripts import offsite_backup as backup

BASE_DIR = Path(__file__).resolve().parent.parent.parent
SCRIPT = BASE_DIR / "scripts" / "offsite_backup.py"

# Made-up values that must never appear in any output.
PASSWORD = "not-a-real-backup-pw-MARKER"
ACCESS_KEY = "made-up-key-id"
SECRET_KEY = "made-up-secret"
FAIL_TOKEN = "made-up-fail-token"
OK_TOKEN = "made-up-ok-token"
# The shape of a post-quantum age public key, and of the older X25519 one.
RECIPIENT = "age1pq1" + "q" * 1952
X25519_RECIPIENT = "age1" + "q" * 58
CA_PEM = "-----BEGIN CERTIFICATE-----\nmade-up\n-----END CERTIFICATE-----\n"
DB_URL = (
    f"postgresql://open_backup:{PASSWORD}@db.example.org:25060/open?sslmode=require"
)
NOW = dt.datetime(2026, 12, 3, 2, 3, 4, tzinfo=dt.UTC)

ENVIRON = {
    "BACKUP_DATABASE_URL": DB_URL,
    "BACKUP_DATABASE_CA_CERT": CA_PEM,
    "BACKUP_AGE_RECIPIENT": RECIPIENT,
    "BACKUP_S3_ENDPOINT": "https://backups.example.org",
    "BACKUP_S3_REGION": "nyc3",
    "BACKUP_S3_BUCKET": "open-backups",
    "BACKUP_S3_ACCESS_KEY_ID": ACCESS_KEY,
    "BACKUP_S3_SECRET_ACCESS_KEY": SECRET_KEY,
    "BACKUP_HEARTBEAT_URL": f"https://monitor.example.org/ok/{OK_TOKEN}",
    "BACKUP_HEARTBEAT_FAIL_URL": f"https://monitor.example.org/fail/{FAIL_TOKEN}",
}
SECRETS = (PASSWORD, SECRET_KEY, OK_TOKEN, FAIL_TOKEN, "made-up\n")


def _config(**changes: str) -> backup.Config:
    return backup.load_config({**ENVIRON, **changes})


# Settings ------------------------------------------------------------------


def test_config_reads_every_setting() -> None:
    config = _config()

    assert config.database == backup.Database(
        host="db.example.org",
        port=25060,
        user="open_backup",
        password=PASSWORD,
        name="open",
    )
    assert config.ca_cert == CA_PEM
    assert config.recipient == RECIPIENT
    assert config.s3_host == "backups.example.org"
    assert config.s3_port == 443
    assert config.bucket == "open-backups"
    assert config.heartbeat_url == ENVIRON["BACKUP_HEARTBEAT_URL"]


@pytest.mark.parametrize(
    "name",
    [
        "BACKUP_DATABASE_URL",
        "BACKUP_DATABASE_CA_CERT",
        "BACKUP_AGE_RECIPIENT",
        "BACKUP_S3_ENDPOINT",
        "BACKUP_S3_REGION",
        "BACKUP_S3_BUCKET",
        "BACKUP_S3_ACCESS_KEY_ID",
        "BACKUP_S3_SECRET_ACCESS_KEY",
    ],
)
@pytest.mark.parametrize("value", [None, "", "   "])
def test_a_missing_setting_is_refused_by_name(name: str, value: str | None) -> None:
    environ = dict(ENVIRON)
    if value is None:
        del environ[name]
    else:
        environ[name] = value

    with pytest.raises(backup.BackupError) as excinfo:
        backup.load_config(environ)

    assert name in str(excinfo.value)


def test_the_heartbeats_are_optional() -> None:
    environ = dict(ENVIRON)
    del environ["BACKUP_HEARTBEAT_URL"]
    environ["BACKUP_HEARTBEAT_FAIL_URL"] = ""

    config = backup.load_config(environ)

    assert config.heartbeat_url is None
    assert config.heartbeat_fail_url is None


@pytest.mark.parametrize(
    "url",
    [
        f"mysql://open_backup:{PASSWORD}@db.example.org/open?sslmode=require",
        f"postgresql://open_backup:{PASSWORD}@/open?sslmode=require",
        f"postgresql://:{PASSWORD}@db.example.org/open?sslmode=require",
        "postgresql://open_backup@db.example.org/open?sslmode=require",
        "postgresql://open_backup:@db.example.org/open?sslmode=require",
        "postgresql://open_backup:%20@db.example.org/open?sslmode=require",
        f"postgresql://open_backup:{PASSWORD}@db.example.org/?sslmode=require",
        f"postgresql://open_backup:{PASSWORD}@db.example.org/open/x?sslmode=require",
        f"postgresql://open_backup:{PASSWORD}@db.example.org:x/open?sslmode=require",
        f"postgresql://open_backup:{PASSWORD}@db.example.org/open?sslmode=disable",
        f"postgresql://open_backup:{PASSWORD}@db.example.org/open?sslmode=prefer",
        f"postgresql://open_backup:{PASSWORD}@db.example.org/open?host=evil.example.org",
        f"postgresql://open_backup:{PASSWORD}@db.example.org/open?sslrootcert=x",
        f"postgresql://open_backup:{PASSWORD}@db.example.org/open?sslmode=require&sslmode=disable",
        f"postgresql://open_backup:{PASSWORD}@db.example.org/open#x",
    ],
)
def test_a_bad_database_url_is_refused_without_its_value(url: str) -> None:
    with pytest.raises(backup.BackupError) as excinfo:
        _config(BACKUP_DATABASE_URL=url)

    message = str(excinfo.value)
    assert "BACKUP_DATABASE_URL" in message
    assert PASSWORD not in message
    assert "db.example.org" not in message


@pytest.mark.parametrize("mode", ["require", "verify-ca", "verify-full", None])
def test_the_database_url_may_name_a_tls_mode(mode: str | None) -> None:
    url = f"postgres://open_backup:{PASSWORD}@db.example.org/open"
    if mode:
        url += f"?sslmode={mode}"

    config = _config(BACKUP_DATABASE_URL=url)

    assert config.database.port == 5432


def test_the_database_url_user_and_password_are_decoded() -> None:
    config = _config(
        BACKUP_DATABASE_URL="postgresql://open%5Fbackup:a%40b%3Ac@db.example.org/open"
    )

    assert config.database.user == "open_backup"
    assert config.database.password == "a@b:c"


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("BACKUP_AGE_RECIPIENT", "age1short"),
        pytest.param("BACKUP_AGE_RECIPIENT", RECIPIENT[:-1], id="age-key-short"),
        pytest.param("BACKUP_AGE_RECIPIENT", RECIPIENT + "q", id="age-key-long"),
        pytest.param(
            "BACKUP_AGE_RECIPIENT", RECIPIENT[:-1] + "b", id="age-key-not-bech32"
        ),
        pytest.param(
            "BACKUP_AGE_RECIPIENT", RECIPIENT.upper(), id="age-key-upper-case"
        ),
        pytest.param("BACKUP_AGE_RECIPIENT", f'"{RECIPIENT}"', id="age-key-quoted"),
        pytest.param(
            "BACKUP_AGE_RECIPIENT", f"{RECIPIENT} {RECIPIENT}", id="age-key-two-keys"
        ),
        pytest.param(
            "BACKUP_AGE_RECIPIENT", "age1tagpq1" + "q" * 1952, id="age-key-hardware-tag"
        ),
        pytest.param(
            "BACKUP_AGE_RECIPIENT",
            "AGE-SECRET-KEY-PQ-1MADEUP",
            id="age-key-private-key",
        ),
        ("BACKUP_AGE_RECIPIENT", "ssh-ed25519 made-up"),
        ("BACKUP_S3_ENDPOINT", "http://backups.example.org"),
        ("BACKUP_S3_ENDPOINT", "https://backups.example.org/path"),
        ("BACKUP_S3_ENDPOINT", "https://user:pw@backups.example.org"),
        ("BACKUP_S3_ENDPOINT", "https://backups.example.org?x=1"),
        ("BACKUP_S3_ENDPOINT", "https://"),
        ("BACKUP_S3_REGION", "NYC 3"),
        ("BACKUP_S3_BUCKET", "Open_Backups"),
        ("BACKUP_S3_BUCKET", "q"),
        ("BACKUP_S3_ACCESS_KEY_ID", "has space"),
        ("BACKUP_DATABASE_CA_CERT", "not a certificate"),
        ("BACKUP_HEARTBEAT_URL", "http://monitor.example.org/ok"),
        ("BACKUP_HEARTBEAT_FAIL_URL", "https:///no-host"),
        ("BACKUP_HEARTBEAT_FAIL_URL", "ftp://monitor.example.org/x"),
    ],
)
def test_a_bad_value_is_refused_by_name_without_its_value(
    name: str, value: str
) -> None:
    with pytest.raises(backup.BackupError) as excinfo:
        _config(**{name: value})

    message = str(excinfo.value)
    assert name in message
    assert value not in message


def test_an_x25519_key_is_refused_with_how_to_make_the_right_one() -> None:
    with pytest.raises(backup.BackupError) as excinfo:
        _config(BACKUP_AGE_RECIPIENT=X25519_RECIPIENT)

    message = str(excinfo.value)
    assert "BACKUP_AGE_RECIPIENT" in message
    assert "X25519" in message
    assert "age-keygen -pq" in message
    assert "1.3.0" in message
    assert X25519_RECIPIENT not in message


def test_the_endpoint_may_name_a_port() -> None:
    config = _config(BACKUP_S3_ENDPOINT="https://backups.example.org:9443")

    assert (config.s3_host, config.s3_port) == ("backups.example.org", 9443)


# The dump --------------------------------------------------------------------


def test_pg_dump_gets_the_connection_through_the_environment() -> None:
    config = _config()
    ca = Path("/made/up/ca.pem")

    env = backup.pg_environment(
        config.database,
        ca,
        {"PATH": "/usr/bin", "PGSERVICE": "x", "PGHOSTADDR": "1.2.3.4", "HOME": "/h"},
    )

    assert env == {
        "PATH": "/usr/bin",
        "HOME": "/h",
        "PGHOST": "db.example.org",
        "PGPORT": "25060",
        "PGUSER": "open_backup",
        "PGPASSWORD": PASSWORD,
        "PGDATABASE": "open",
        "PGSSLMODE": "verify-full",
        "PGSSLROOTCERT": str(ca),
        "PGCONNECT_TIMEOUT": "10",
        "PGAPPNAME": "open-offsite-backup",
    }


def test_the_command_lines_hold_no_secret() -> None:
    commands = [
        backup.dump_command(),
        backup.encrypt_command(RECIPIENT, Path("/tmp/x/out.dump.age")),  # noqa: S108 - a path in a command that never runs
    ]

    assert commands[0] == [
        "pg_dump",
        "--format=custom",
        "--no-owner",
        "--no-privileges",
        "--no-password",
    ]
    assert commands[1] == ["age", "-r", RECIPIENT, "-o", "/tmp/x/out.dump.age"]  # noqa: S108 - a path in a command that never runs
    for command in commands:
        for secret in SECRETS:
            assert all(secret not in part for part in command)


def test_the_object_key_is_dated_in_utc() -> None:
    local = NOW.astimezone(dt.timezone(dt.timedelta(hours=-5)))

    assert backup.object_key(local) == "open/2026/12/03/open-20261203T020304Z.dump.age"


# SigV4 -----------------------------------------------------------------------


def test_the_signer_matches_botocore() -> None:
    # The expected signature was computed once with botocore 1.44.18
    # (S3SigV4Auth, service s3, region nyc3, the same made-up key pair,
    # time, host, path, headers, and body), outside this project:
    # `uv run --no-project --with botocore python vec.py` in a scratch
    # directory. botocore is not a dependency.
    body = b"made-up encrypted backup bytes"
    digest = hashlib.sha256(body).hexdigest()

    headers = backup.sign_request(
        method="PUT",
        host="backups.example.org:9443",
        path="/open-backups/open/2026/12/03/open-20261203T020304Z.dump.age",
        region="nyc3",
        access_key=ACCESS_KEY,
        secret_key=SECRET_KEY,
        headers={
            "Content-Length": str(len(body)),
            "Content-Type": "application/octet-stream",
            "x-amz-acl": "private",
        },
        payload_sha256=digest,
        now=NOW,
    )

    assert digest == "6237daf3f835c8c92e9bea3d34765035e29eed83e41574afb404a20654f317ec"
    assert headers["x-amz-date"] == "20261203T020304Z"
    assert headers["x-amz-content-sha256"] == digest
    assert headers["Authorization"] == (
        "AWS4-HMAC-SHA256 Credential=made-up-key-id/20261203/nyc3/s3/aws4_request, "
        "SignedHeaders=content-length;content-type;host;x-amz-acl;"
        "x-amz-content-sha256;x-amz-date, "
        "Signature=8fc34e810e276caca55540ea89dd6000639d6af3b7f2a0e7fc72b486dd0a88d6"
    )


# Fakes -----------------------------------------------------------------------


class FakeProcess:
    def __init__(self, code: int, stdout: IO[bytes] | None = None) -> None:
        self.code = code
        self.stdout = stdout

    def wait(self, timeout: float | None = None) -> int:
        return self.code


class FakePopen:
    """Stands in for subprocess.Popen: age writes made-up bytes."""

    def __init__(self, dump_code: int = 0, age_code: int = 0, size: int = 64) -> None:
        self.dump_code = dump_code
        self.age_code = age_code
        self.size = size
        self.calls: list[tuple[list[str], dict[str, Any]]] = []

    def __call__(self, args: Sequence[str], **kwargs: Any) -> FakeProcess:
        command = list(args)
        self.calls.append((command, kwargs))
        if command[0] == "pg_dump":
            read, write = os.pipe()
            os.close(write)
            return FakeProcess(self.dump_code, os.fdopen(read, "rb"))
        output = Path(command[command.index("-o") + 1])
        output.write_bytes(b"age-encryption.org/v1\n" + b"x" * self.size)
        return FakeProcess(self.age_code)


class FakeResponse:
    def __init__(self, status: int) -> None:
        self.status = status

    def read(self) -> bytes:
        return b""


class FakeConnection:
    def __init__(self, record: list[dict[str, Any]], status: int) -> None:
        self.record = record
        self.status = status

    def request(
        self, method: str, url: str, body: Any = None, headers: Any = None
    ) -> None:
        data = body.read() if hasattr(body, "read") else body
        self.record.append(
            {"method": method, "url": url, "body": data, "headers": dict(headers or {})}
        )

    def getresponse(self) -> FakeResponse:
        return FakeResponse(self.status)

    def close(self) -> None:
        pass


class FakeConnector:
    def __init__(self, status: int = 200, heartbeat_status: int = 200) -> None:
        self.status = status
        self.heartbeat_status = heartbeat_status
        self.requests: list[dict[str, Any]] = []
        self.opened: list[tuple[str, int, float]] = []

    def __call__(self, host: str, port: int, timeout: float) -> FakeConnection:
        self.opened.append((host, port, timeout))
        status = self.status if host == "backups.example.org" else self.heartbeat_status
        return FakeConnection(self.requests, status)


@pytest.fixture
def tmp_root(tmp_path: Path) -> Iterator[Path]:
    root = tmp_path / "work"
    root.mkdir()
    yield root
    # The job removes its own work directory.
    assert list(root.iterdir()) == []


def _main(
    popen: FakePopen, connector: FakeConnector, root: Path, environ: dict[str, str]
) -> int:
    return backup.main(
        environ=environ,
        now=NOW,
        popen=popen,
        connect=connector,
        temp_root=root,
    )


# The flow ----------------------------------------------------------------


def test_a_backup_pipes_the_dump_into_age_and_uploads_it(
    tmp_root: Path, caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    caplog.set_level(logging.INFO)
    popen = FakePopen(size=100)
    connector = FakeConnector()

    code = _main(popen, connector, tmp_root, ENVIRON)

    assert code == 0
    (dump, dump_kwargs), (age, age_kwargs) = popen.calls
    assert dump == backup.dump_command()
    assert dump_kwargs["env"]["PGSSLMODE"] == "verify-full"
    assert dump_kwargs["env"]["PGPASSWORD"] == PASSWORD
    ca_path = Path(dump_kwargs["env"]["PGSSLROOTCERT"])
    assert ca_path.parent.parent == tmp_root
    assert age[:3] == ["age", "-r", RECIPIENT]
    assert age_kwargs["stdin"] is not None
    assert "PGPASSWORD" not in age_kwargs.get("env", {})

    put, ok = connector.requests
    key = "open/2026/12/03/open-20261203T020304Z.dump.age"
    assert put["method"] == "PUT"
    assert put["url"] == f"/open-backups/{key}"
    assert put["body"] == b"age-encryption.org/v1\n" + b"x" * 100
    assert put["headers"]["x-amz-acl"] == "private"
    assert put["headers"]["Content-Length"] == str(len(put["body"]))
    assert (
        put["headers"]["x-amz-content-sha256"]
        == hashlib.sha256(put["body"]).hexdigest()
    )
    assert put["headers"]["Authorization"].startswith("AWS4-HMAC-SHA256 ")
    assert ok["method"] == "GET"
    assert ok["url"] == f"/ok/{OK_TOKEN}"
    assert connector.opened[0] == ("backups.example.org", 443, backup.UPLOAD_TIMEOUT)
    assert connector.opened[1] == ("monitor.example.org", 443, 10)

    output = caplog.text + "".join(capsys.readouterr())
    assert key in output
    for secret in SECRETS:
        assert secret not in output
    assert "monitor.example.org" not in output


def test_the_ca_certificate_file_is_private(tmp_root: Path) -> None:
    modes: list[int] = []
    contents: list[str] = []

    class Recording(FakePopen):
        def __call__(self, args: Sequence[str], **kwargs: Any) -> FakeProcess:
            if args[0] == "pg_dump":
                ca = Path(kwargs["env"]["PGSSLROOTCERT"])
                modes.append(stat.S_IMODE(ca.stat().st_mode))
                contents.append(ca.read_text())
            return super().__call__(args, **kwargs)

    assert _main(Recording(), FakeConnector(), tmp_root, ENVIRON) == 0
    assert modes == [0o600]
    assert contents == [CA_PEM]


@pytest.mark.parametrize(("dump_code", "age_code"), [(1, 0), (0, 1), (1, 1)])
def test_a_failed_process_fails_the_backup_and_uploads_nothing(
    tmp_root: Path, dump_code: int, age_code: int
) -> None:
    connector = FakeConnector()

    code = _main(FakePopen(dump_code, age_code), connector, tmp_root, ENVIRON)

    assert code == 1
    (fail,) = connector.requests
    assert fail["method"] == "GET"
    assert fail["url"] == f"/fail/{FAIL_TOKEN}"


def test_an_unexpected_error_fails_the_backup_naming_only_its_class(
    tmp_root: Path, caplog: pytest.LogCaptureFixture
) -> None:
    def broken(args: Sequence[str], **kwargs: Any) -> FakeProcess:
        raise RuntimeError(PASSWORD)

    connector = FakeConnector()

    code = backup.main(
        environ=ENVIRON, now=NOW, popen=broken, connect=connector, temp_root=tmp_root
    )

    assert code == 1
    assert [r["url"] for r in connector.requests] == [f"/fail/{FAIL_TOKEN}"]
    assert "RuntimeError" in caplog.text
    assert PASSWORD not in caplog.text


def test_a_missing_program_fails_the_backup(tmp_root: Path) -> None:
    def missing(args: Sequence[str], **kwargs: Any) -> FakeProcess:
        raise FileNotFoundError(args[0])

    connector = FakeConnector()

    code = backup.main(
        environ=ENVIRON, now=NOW, popen=missing, connect=connector, temp_root=tmp_root
    )

    assert code == 1
    assert [r["url"] for r in connector.requests] == [f"/fail/{FAIL_TOKEN}"]


def test_a_refused_upload_fails_the_backup(
    tmp_root: Path, caplog: pytest.LogCaptureFixture
) -> None:
    connector = FakeConnector(status=403)

    code = _main(FakePopen(), connector, tmp_root, ENVIRON)

    assert code == 1
    assert [r["method"] for r in connector.requests] == ["PUT", "GET"]
    assert connector.requests[1]["url"] == f"/fail/{FAIL_TOKEN}"
    assert "403" in caplog.text


def test_a_file_over_the_single_put_limit_is_refused(
    tmp_root: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(backup, "MAX_UPLOAD_BYTES", 50)
    connector = FakeConnector()

    code = _main(FakePopen(size=100), connector, tmp_root, ENVIRON)

    assert code == 1
    assert [r["method"] for r in connector.requests] == ["GET"]
    assert "5 GiB" in caplog.text


def test_bad_settings_fail_without_a_value_and_call_the_fail_heartbeat(
    tmp_root: Path, caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    environ = {
        **ENVIRON,
        "BACKUP_DATABASE_URL": "postgresql://open_backup@db.example.org/open",
    }
    popen = FakePopen()
    connector = FakeConnector()

    code = _main(popen, connector, tmp_root, environ)

    assert code == 1
    assert popen.calls == []
    assert [r["url"] for r in connector.requests] == [f"/fail/{FAIL_TOKEN}"]
    output = caplog.text + "".join(capsys.readouterr())
    assert "BACKUP_DATABASE_URL" in output
    assert "db.example.org" not in output


def test_an_x25519_key_fails_the_backup_before_any_dump(
    tmp_root: Path, caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    environ = {**ENVIRON, "BACKUP_AGE_RECIPIENT": X25519_RECIPIENT}
    popen = FakePopen()
    connector = FakeConnector()

    code = _main(popen, connector, tmp_root, environ)

    assert code == 1
    assert popen.calls == []
    assert [r["url"] for r in connector.requests] == [f"/fail/{FAIL_TOKEN}"]
    output = caplog.text + "".join(capsys.readouterr())
    assert "age-keygen -pq" in output
    assert X25519_RECIPIENT not in output


def test_a_bad_fail_heartbeat_url_is_never_requested(tmp_root: Path) -> None:
    environ = {**ENVIRON, "BACKUP_HEARTBEAT_FAIL_URL": "http://monitor.example.org/x"}
    connector = FakeConnector()

    assert _main(FakePopen(), connector, tmp_root, environ) == 1
    assert connector.requests == []


def test_no_heartbeat_is_fine(tmp_root: Path) -> None:
    environ = dict(ENVIRON)
    del environ["BACKUP_HEARTBEAT_URL"]
    del environ["BACKUP_HEARTBEAT_FAIL_URL"]
    connector = FakeConnector()

    assert _main(FakePopen(), connector, tmp_root, environ) == 0
    assert [r["method"] for r in connector.requests] == ["PUT"]


def test_a_failed_success_heartbeat_still_counts_the_backup(
    tmp_root: Path, caplog: pytest.LogCaptureFixture
) -> None:
    connector = FakeConnector(heartbeat_status=500)

    assert _main(FakePopen(), connector, tmp_root, ENVIRON) == 0
    assert "heartbeat" in caplog.text
    assert OK_TOKEN not in caplog.text


def test_the_upload_uses_a_verifying_tls_context() -> None:
    connection = backup.https_connection("backups.example.org", 443, 10)
    try:
        context = connection._context  # type: ignore[attr-defined]
        assert context.check_hostname is True
        assert context.verify_mode.name == "CERT_REQUIRED"
        assert connection.timeout == 10
    finally:
        connection.close()


# The settings check (--check) ------------------------------------------------


class FakePsql:
    """Stands in for subprocess.Popen running psql: prints a made-up answer."""

    def __init__(self, answer: bytes = b"on\n", code: int = 0) -> None:
        self.answer = answer
        self.code = code
        self.calls: list[tuple[list[str], dict[str, Any]]] = []

    def __call__(self, args: Sequence[str], **kwargs: Any) -> FakeProcess:
        self.calls.append((list(args), kwargs))
        return FakeProcess(self.code, io.BytesIO(self.answer))


def _check(
    popen: Any, connector: FakeConnector, root: Path, environ: dict[str, str]
) -> int:
    return backup.main(
        environ=environ,
        now=NOW,
        popen=popen,
        connect=connector,
        temp_root=root,
        check=True,
    )


def test_the_check_refuses_an_x25519_key_before_it_connects(
    tmp_root: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    popen = FakePsql()
    connector = FakeConnector()

    code = _check(
        popen,
        connector,
        tmp_root,
        {**ENVIRON, "BACKUP_AGE_RECIPIENT": X25519_RECIPIENT},
    )

    assert code == 1
    assert popen.calls == []
    assert connector.requests == []
    assert "age-keygen -pq" in caplog.text
    assert "check ok" not in caplog.text
    assert X25519_RECIPIENT not in caplog.text


def test_the_check_asks_psql_whether_the_session_is_read_only(
    tmp_root: Path, caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    caplog.set_level(logging.INFO)
    cas: list[str] = []

    class Recording(FakePsql):
        def __call__(self, args: Sequence[str], **kwargs: Any) -> FakeProcess:
            ca = Path(kwargs["env"]["PGSSLROOTCERT"])
            assert stat.S_IMODE(ca.stat().st_mode) == 0o600
            cas.append(ca.read_text())
            return super().__call__(args, **kwargs)

    popen = Recording()
    connector = FakeConnector()

    code = _check(popen, connector, tmp_root, ENVIRON)

    assert code == 0
    ((command, kwargs),) = popen.calls
    assert command == backup.check_command()
    assert command[0] == "psql"
    assert "SHOW default_transaction_read_only" in command
    assert kwargs["stdout"] is not None
    env = kwargs["env"]
    assert env["PGSSLMODE"] == "verify-full"
    assert env["PGHOST"] == "db.example.org"
    assert env["PGUSER"] == "open_backup"
    assert env["PGPASSWORD"] == PASSWORD
    assert cas == [CA_PEM]
    assert all(PASSWORD not in part for part in command)
    # No heartbeat, no upload: a check is not a backup.
    assert connector.opened == []
    assert connector.requests == []
    output = caplog.text + "".join(capsys.readouterr())
    assert "check ok" in output
    for secret in SECRETS:
        assert secret not in output
    assert "db.example.org" not in output


@pytest.mark.parametrize(
    ("answer", "code"), [(b"off\n", 0), (b"", 0), (b"on\n", 2), (b"", 2)]
)
def test_the_check_fails_unless_psql_says_on(
    tmp_root: Path, caplog: pytest.LogCaptureFixture, answer: bytes, code: int
) -> None:
    connector = FakeConnector()

    result = _check(FakePsql(answer, code), connector, tmp_root, ENVIRON)

    assert result == 1
    assert "check failed" in caplog.text
    assert connector.opened == []
    for secret in SECRETS:
        assert secret not in caplog.text


def test_the_check_refuses_a_bad_setting_by_name_without_a_heartbeat(
    tmp_root: Path, caplog: pytest.LogCaptureFixture
) -> None:
    environ = dict(ENVIRON)
    del environ["BACKUP_S3_BUCKET"]
    popen = FakePsql()
    connector = FakeConnector()

    code = _check(popen, connector, tmp_root, environ)

    assert code == 1
    assert "BACKUP_S3_BUCKET" in caplog.text
    assert popen.calls == []
    assert connector.opened == []


def test_the_check_fails_when_psql_is_missing(
    tmp_root: Path, caplog: pytest.LogCaptureFixture
) -> None:
    def missing(args: Sequence[str], **kwargs: Any) -> FakeProcess:
        raise FileNotFoundError(2, "No such file", args[0])

    connector = FakeConnector()

    assert _check(missing, connector, tmp_root, ENVIRON) == 1
    assert "psql" in caplog.text
    assert connector.opened == []


def _script(*args: str, environ: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        env={"PATH": os.environ.get("PATH", ""), **environ},
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


@pytest.mark.parametrize("args", [["--bogus"], ["--check", "--check"], ["check"]])
def test_the_script_refuses_any_other_argument(args: list[str]) -> None:
    result = _script(*args, environ={})

    assert result.returncode == 2
    assert "--check" in result.stderr


def test_the_script_check_refuses_a_missing_setting_by_name() -> None:
    environ = dict(ENVIRON)
    del environ["BACKUP_DATABASE_CA_CERT"]

    result = _script("--check", environ=environ)

    assert result.returncode == 1
    assert "BACKUP_DATABASE_CA_CERT" in result.stderr
    for secret in SECRETS:
        assert secret not in result.stderr + result.stdout


# Runs with Debian's python3 in the backup image --------------------------


def test_script_imports_only_the_standard_library() -> None:
    tree = ast.parse(SCRIPT.read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.module is not None
            names.add(node.module.split(".")[0])
    assert names
    assert names <= set(sys.stdlib_module_names) | {"__future__"}


def test_script_is_valid_python_3_13() -> None:
    ast.parse(SCRIPT.read_text(encoding="utf-8"), feature_version=(3, 13))
