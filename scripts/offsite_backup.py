"""Take an encrypted, off-platform copy of production's database (#67).

The off-platform backup job (ADR 0089) runs this daily in the backup
image (`backup/Dockerfile`), in a DigitalOcean team of its own. It
imports only the standard library: the image runs it with Debian's
python3, with no virtualenv.

What it does:

1. Reads its settings from the environment only (below). A missing or bad
   setting is refused by name; no value is ever logged.
2. Runs `pg_dump --format=custom --no-owner --no-privileges` as the
   read-only backup user, always with `sslmode=verify-full` against the CA
   certificate in BACKUP_DATABASE_CA_CERT. The connection reaches pg_dump
   through PG* environment variables, never its command line.
3. Pipes the dump straight into `age -r <recipient>`, so the plain dump
   never touches disk or the network. Either process failing fails the
   backup.
4. Uploads the encrypted file with one SigV4-signed HTTPS PUT (private,
   with the body's sha256) to
   `open/YYYY/MM/DD/open-YYYYMMDDTHHMMSSZ.dump.age` in the bucket. A file
   over 5 GiB (the single PUT limit) is refused.
5. On success requests BACKUP_HEARTBEAT_URL; on any failure requests
   BACKUP_HEARTBEAT_FAIL_URL and exits 1. Both are optional, https only,
   with a 10 second timeout.

With `--check` (`open-backup-run --check` on the Droplet), it reads and
checks the same settings, then connects as the backup user the same way
pg_dump would (PG* variables, verify-full against the CA) and runs
`psql -c "SHOW default_transaction_read_only"`, which must answer `on`.
Its own lines (`check ok`, `check failed`) name steps and settings only,
never a value. psql's own error, which reaches the log, can name the
database's host, its IP address, the port, and the user: it is the
diagnosis, so it is kept, but summarize it rather than paste it into an
issue. It exits 0 when both pass, 1 otherwise. It dumps nothing, uploads nothing, and requests no
heartbeat: a check is not a backup, and a failed check during setup must
not alert anyone. Any other argument exits 2.

Settings:

- BACKUP_DATABASE_URL: postgres:// or postgresql:// with a host, user,
  password, and database name. The only query option allowed is sslmode
  (require, verify-ca, or verify-full); the job uses verify-full anyway.
- BACKUP_DATABASE_CA_CERT: the database's CA certificate, in PEM.
- BACKUP_AGE_RECIPIENT: the post-quantum age public key (age1pq1...), made
  with `age-keygen -pq` (age 1.3.0 or later). The older X25519 kind is
  refused. The private key is never in this team's job.
- BACKUP_S3_ENDPOINT: https://host[:port], such as the Spaces region's
  endpoint. Requests are path style: /bucket/key.
- BACKUP_S3_REGION, BACKUP_S3_BUCKET, BACKUP_S3_ACCESS_KEY_ID,
  BACKUP_S3_SECRET_ACCESS_KEY: the bucket and its key.
- BACKUP_HEARTBEAT_URL, BACKUP_HEARTBEAT_FAIL_URL: optional check-in URLs,
  such as a Healthchecks.io check's.

Logs name the steps, the object key, and the size. They never hold a
password, a key, or a URL with credentials. pg_dump's own errors, which
reach the log, can name the database's host, port, user, and database.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import http.client
import logging
import os
import re
import shutil
import ssl
import subprocess
import sys
import tempfile
import urllib.parse
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Any, Protocol

logger = logging.getLogger("offsite_backup")

# One PUT holds at most 5 GiB (S3's limit, which Spaces follows).
MAX_UPLOAD_BYTES = 5 * 1024**3
UPLOAD_TIMEOUT = 60.0
HEARTBEAT_TIMEOUT = 10.0
APP_NAME = "open-offsite-backup"
TLS_MODES = frozenset({"require", "verify-ca", "verify-full"})
# A post-quantum (ML-KEM-768 and X25519) recipient: 1,216 bytes of key and
# a 6 character checksum, in bech32. Then the older X25519 one, known only
# to refuse it with a message of its own.
AGE_RECIPIENT = re.compile(r"age1pq1[02-9ac-hj-np-z]{1952}")
X25519_RECIPIENT = re.compile(r"age1[02-9ac-hj-np-z]{58}")
BUCKET = re.compile(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]")
REGION = re.compile(r"[a-z0-9][a-z0-9-]{0,31}")
# Libpq variables kept from the parent environment: none. Every PG*
# variable is dropped, so nothing reroutes or weakens the connection.
KEPT_VARIABLES = ("PATH", "HOME", "LANG", "LC_ALL", "TZ")
DEFAULT_PATH = "/usr/local/bin:/usr/bin:/bin"


class BackupError(Exception):
    """The backup cannot go on. The message never holds a setting's value."""


@dataclass(frozen=True)
class Database:
    host: str
    port: int
    user: str
    password: str
    name: str


@dataclass(frozen=True)
class Config:
    database: Database
    ca_cert: str
    recipient: str
    s3_host: str
    s3_port: int
    region: str
    bucket: str
    access_key: str
    secret_key: str
    heartbeat_url: str | None
    heartbeat_fail_url: str | None


# Settings ----------------------------------------------------------------


def _required(environ: Mapping[str, str], name: str) -> str:
    value = environ.get(name, "")
    if not value.strip():
        raise BackupError(f"{name} is not set")
    return value


def parse_database_url(url: str) -> Database:
    """Read BACKUP_DATABASE_URL. Errors name the variable only."""
    name = "BACKUP_DATABASE_URL"
    try:
        parts = urllib.parse.urlsplit(url.strip())
        port = parts.port or 5432
    except ValueError:
        raise BackupError(f"{name} is not a valid URL") from None
    if parts.scheme not in ("postgres", "postgresql"):
        raise BackupError(f"{name} must start with postgres:// or postgresql://")
    if not parts.hostname:
        raise BackupError(f"{name} has no host")
    user = urllib.parse.unquote(parts.username or "")
    password = urllib.parse.unquote(parts.password or "")
    if not user:
        raise BackupError(f"{name} has no user")
    if not password.strip():
        raise BackupError(f"{name} has no password")
    database = urllib.parse.unquote(parts.path.removeprefix("/"))
    if not database or "/" in database:
        raise BackupError(f"{name} must name exactly one database")
    if parts.fragment:
        raise BackupError(f"{name} must not have a fragment")
    try:
        options = urllib.parse.parse_qsl(
            parts.query, keep_blank_values=True, strict_parsing=bool(parts.query)
        )
    except ValueError:
        raise BackupError(f"{name} has a malformed query") from None
    for key, value in options:
        if key != "sslmode":
            raise BackupError(f"{name} may set only sslmode in its query")
        if value not in TLS_MODES:
            raise BackupError(
                f"{name} sslmode must be require, verify-ca, or verify-full"
            )
    return Database(parts.hostname, port, user, password, database)


def _https_url(name: str, value: str) -> str:
    try:
        parts = urllib.parse.urlsplit(value.strip())
        parts.port  # noqa: B018 (raises on a bad port)
    except ValueError:
        raise BackupError(f"{name} is not a valid URL") from None
    if parts.scheme != "https" or not parts.hostname:
        raise BackupError(f"{name} must be an https URL with a host")
    return value.strip()


def _optional_url(environ: Mapping[str, str], name: str) -> str | None:
    value = environ.get(name, "")
    if not value.strip():
        return None
    return _https_url(name, value)


def _endpoint(value: str) -> tuple[str, int]:
    name = "BACKUP_S3_ENDPOINT"
    _https_url(name, value)
    parts = urllib.parse.urlsplit(value.strip())
    if parts.username or parts.password:
        raise BackupError(f"{name} must not hold a user or password")
    if parts.path not in ("", "/") or parts.query or parts.fragment:
        raise BackupError(f"{name} must be https://host[:port] only")
    assert parts.hostname is not None  # noqa: S101 - for mypy: _https_url requires a host
    return parts.hostname, parts.port or 443


def load_config(environ: Mapping[str, str]) -> Config:
    """Read and check every setting."""
    database = parse_database_url(_required(environ, "BACKUP_DATABASE_URL"))
    ca_cert = _required(environ, "BACKUP_DATABASE_CA_CERT")
    if "-----BEGIN CERTIFICATE-----" not in ca_cert:
        raise BackupError("BACKUP_DATABASE_CA_CERT is not a PEM certificate")
    recipient = _required(environ, "BACKUP_AGE_RECIPIENT").strip()
    if X25519_RECIPIENT.fullmatch(recipient):
        raise BackupError(
            "BACKUP_AGE_RECIPIENT is an X25519 key, which the backup does not "
            "accept: make a post-quantum key pair with `age-keygen -pq` "
            "(age 1.3.0 or later)"
        )
    if not AGE_RECIPIENT.fullmatch(recipient):
        raise BackupError(
            "BACKUP_AGE_RECIPIENT is not a post-quantum age public key (age1pq1...)"
        )
    s3_host, s3_port = _endpoint(_required(environ, "BACKUP_S3_ENDPOINT"))
    region = _required(environ, "BACKUP_S3_REGION").strip()
    if not REGION.fullmatch(region):
        raise BackupError("BACKUP_S3_REGION is not a region name")
    bucket = _required(environ, "BACKUP_S3_BUCKET").strip()
    if not BUCKET.fullmatch(bucket):
        raise BackupError("BACKUP_S3_BUCKET is not a bucket name")
    access_key = _required(environ, "BACKUP_S3_ACCESS_KEY_ID").strip()
    if any(char.isspace() for char in access_key):
        raise BackupError("BACKUP_S3_ACCESS_KEY_ID must not hold a space")
    secret_key = _required(environ, "BACKUP_S3_SECRET_ACCESS_KEY").strip()
    return Config(
        database=database,
        ca_cert=ca_cert,
        recipient=recipient,
        s3_host=s3_host,
        s3_port=s3_port,
        region=region,
        bucket=bucket,
        access_key=access_key,
        secret_key=secret_key,
        heartbeat_url=_optional_url(environ, "BACKUP_HEARTBEAT_URL"),
        heartbeat_fail_url=_optional_url(environ, "BACKUP_HEARTBEAT_FAIL_URL"),
    )


# The dump ------------------------------------------------------------------


def _base_environment(base: Mapping[str, str]) -> dict[str, str]:
    env = {name: base[name] for name in KEPT_VARIABLES if name in base}
    env.setdefault("PATH", DEFAULT_PATH)
    return env


def pg_environment(
    database: Database, ca_path: Path, base: Mapping[str, str]
) -> dict[str, str]:
    """pg_dump's environment: the connection, verify-full, no other PG*."""
    return {
        **_base_environment(base),
        "PGHOST": database.host,
        "PGPORT": str(database.port),
        "PGUSER": database.user,
        "PGPASSWORD": database.password,
        "PGDATABASE": database.name,
        "PGSSLMODE": "verify-full",
        "PGSSLROOTCERT": str(ca_path),
        "PGCONNECT_TIMEOUT": "10",
        "PGAPPNAME": APP_NAME,
    }


def check_command() -> list[str]:
    return [
        "psql",
        "--no-psqlrc",
        "--no-password",
        "--tuples-only",
        "--no-align",
        "--command",
        "SHOW default_transaction_read_only",
    ]


def dump_command() -> list[str]:
    return [
        "pg_dump",
        "--format=custom",
        "--no-owner",
        "--no-privileges",
        "--no-password",
    ]


def encrypt_command(recipient: str, output: Path) -> list[str]:
    return ["age", "-r", recipient, "-o", str(output)]


def object_key(now: dt.datetime) -> str:
    utc = now.astimezone(dt.UTC)
    return f"open/{utc:%Y/%m/%d}/open-{utc:%Y%m%dT%H%M%SZ}.dump.age"


class Process(Protocol):
    stdout: IO[bytes] | None

    def wait(self, timeout: float | None = None) -> int: ...


Popen = Callable[..., Process]


def write_ca_file(config: Config, work: Path) -> Path:
    """Write the CA certificate to a new file only this user can read."""
    ca_path = work / "ca.pem"
    descriptor = os.open(ca_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        handle.write(config.ca_cert)
    return ca_path


def check_settings(
    config: Config,
    popen: Popen,
    temp_root: Path | None,
    base_env: Mapping[str, str],
) -> None:
    """Connect as pg_dump would; require a read-only session.

    Raises BackupError when psql fails or the session can write.
    """
    work = Path(tempfile.mkdtemp(prefix="offsite-backup-check-", dir=temp_root))
    try:
        ca_path = write_ca_file(config, work)
        try:
            psql = popen(
                check_command(),
                stdout=subprocess.PIPE,
                env=pg_environment(config.database, ca_path, base_env),
            )
        except OSError as error:
            raise BackupError(
                f"could not start psql ({type(error).__name__})"
            ) from None
        answer = psql.stdout.read() if psql.stdout is not None else b""
        if psql.stdout is not None:
            psql.stdout.close()
        code = psql.wait()
    finally:
        shutil.rmtree(work, ignore_errors=True)
    if code != 0:
        raise BackupError(f"psql could not connect as the backup user (exit {code})")
    if answer.decode("utf-8", "replace").strip() != "on":
        raise BackupError(
            "the backup user's session is not read-only: "
            "default_transaction_read_only is not on"
        )


def dump_and_encrypt(
    config: Config,
    work: Path,
    output: Path,
    popen: Popen,
    base_env: Mapping[str, str],
) -> None:
    """Run pg_dump into age. Raises BackupError when either fails."""
    ca_path = write_ca_file(config, work)
    try:
        dump = popen(
            dump_command(),
            stdout=subprocess.PIPE,
            env=pg_environment(config.database, ca_path, base_env),
        )
        try:
            encrypt = popen(
                encrypt_command(config.recipient, output),
                stdin=dump.stdout,
                env=_base_environment(base_env),
            )
        finally:
            # The parent's copy of the pipe: age holds the read end now, so
            # pg_dump gets SIGPIPE if age stops.
            if dump.stdout is not None:
                dump.stdout.close()
    except OSError as error:
        raise BackupError(
            f"could not start pg_dump or age ({type(error).__name__})"
        ) from None
    age_code = encrypt.wait()
    dump_code = dump.wait()
    if dump_code != 0 or age_code != 0:
        raise BackupError(
            f"the dump failed: pg_dump exited {dump_code}, age exited {age_code}"
        )


# SigV4 -----------------------------------------------------------------


def _hmac(key: bytes, message: str) -> bytes:
    return hmac.new(key, message.encode("utf-8"), hashlib.sha256).digest()


def sign_request(
    *,
    method: str,
    host: str,
    path: str,
    region: str,
    access_key: str,
    secret_key: str,
    headers: Mapping[str, str],
    payload_sha256: str,
    now: dt.datetime,
) -> dict[str, str]:
    """Return headers plus Host, x-amz-date, x-amz-content-sha256, and
    Authorization, signed with AWS Signature Version 4 for service s3.

    path is the canonical URI, already encoded. There is no query string.
    """
    utc = now.astimezone(dt.UTC)
    amz_date = utc.strftime("%Y%m%dT%H%M%SZ")
    day = utc.strftime("%Y%m%d")
    signed = {
        **dict(headers),
        "Host": host,
        "x-amz-date": amz_date,
        "x-amz-content-sha256": payload_sha256,
    }
    canonical = {
        name.lower(): " ".join(value.split()) for name, value in signed.items()
    }
    names = sorted(canonical)
    canonical_request = "\n".join(
        [
            method,
            path,
            "",
            "".join(f"{name}:{canonical[name]}\n" for name in names),
            ";".join(names),
            payload_sha256,
        ]
    )
    scope = f"{day}/{region}/s3/aws4_request"
    string_to_sign = "\n".join(
        [
            "AWS4-HMAC-SHA256",
            amz_date,
            scope,
            hashlib.sha256(canonical_request.encode("utf-8")).hexdigest(),
        ]
    )
    key = _hmac(("AWS4" + secret_key).encode("utf-8"), day)
    key = _hmac(key, region)
    key = _hmac(key, "s3")
    key = _hmac(key, "aws4_request")
    signature = hmac.new(
        key, string_to_sign.encode("utf-8"), hashlib.sha256
    ).hexdigest()
    signed["Authorization"] = (
        f"AWS4-HMAC-SHA256 Credential={access_key}/{scope}, "
        f"SignedHeaders={';'.join(names)}, Signature={signature}"
    )
    return signed


# HTTPS -------------------------------------------------------------------


class Connection(Protocol):
    def request(
        self,
        method: str,
        url: str,
        body: Any = None,
        headers: Mapping[str, str] = ...,
    ) -> None: ...

    def getresponse(self) -> Any: ...

    def close(self) -> None: ...


Connect = Callable[[str, int, float], Connection]


def https_connection(
    host: str, port: int, timeout: float
) -> http.client.HTTPSConnection:
    """An HTTPS connection that verifies the server's certificate and name."""
    return http.client.HTTPSConnection(
        host, port, timeout=timeout, context=ssl.create_default_context()
    )


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def upload(
    config: Config, path: Path, key: str, now: dt.datetime, connect: Connect
) -> None:
    """PUT the file at path to the bucket under key."""
    size = path.stat().st_size
    if size > MAX_UPLOAD_BYTES:
        raise BackupError(
            f"the encrypted dump is {size} bytes, over the 5 GiB single upload limit"
        )
    url_path = "/" + urllib.parse.quote(f"{config.bucket}/{key}", safe="/-_.~")
    host = (
        config.s3_host
        if config.s3_port == 443
        else f"{config.s3_host}:{config.s3_port}"
    )
    headers = sign_request(
        method="PUT",
        host=host,
        path=url_path,
        region=config.region,
        access_key=config.access_key,
        secret_key=config.secret_key,
        headers={
            "Content-Length": str(size),
            "Content-Type": "application/octet-stream",
            "x-amz-acl": "private",
        },
        payload_sha256=_sha256_file(path),
        now=now,
    )
    connection = connect(config.s3_host, config.s3_port, UPLOAD_TIMEOUT)
    try:
        with path.open("rb") as body:
            connection.request("PUT", url_path, body=body, headers=headers)
            response = connection.getresponse()
            response.read()
    except (OSError, http.client.HTTPException) as error:
        raise BackupError(f"the upload failed ({type(error).__name__})") from None
    finally:
        connection.close()
    if response.status != 200:
        raise BackupError(f"the upload was refused with status {response.status}")


def heartbeat(url: str, connect: Connect) -> bool:
    """GET a check-in URL. Never logs it. Returns whether it answered 2xx."""
    parts = urllib.parse.urlsplit(url)
    assert parts.hostname is not None  # noqa: S101 - for mypy: _https_url checked it at load
    target = parts.path or "/"
    if parts.query:
        target += "?" + parts.query
    try:
        connection = connect(parts.hostname, parts.port or 443, HEARTBEAT_TIMEOUT)
        try:
            connection.request("GET", target, headers={"User-Agent": APP_NAME})
            response = connection.getresponse()
            response.read()
        finally:
            connection.close()
    except (OSError, http.client.HTTPException) as error:
        logger.warning("heartbeat failed (%s)", type(error).__name__)
        return False
    if not 200 <= response.status < 300:
        logger.warning("heartbeat answered status %s", response.status)
        return False
    return True


# Main --------------------------------------------------------------------


def _fail_heartbeat_url(environ: Mapping[str, str]) -> str | None:
    """The fail URL, read apart from the rest, so bad settings still alert."""
    try:
        return _optional_url(environ, "BACKUP_HEARTBEAT_FAIL_URL")
    except BackupError as error:
        logger.error("%s", error)
        return None


def utc_now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


Clock = Callable[[], dt.datetime]


def run(
    config: Config,
    now: dt.datetime,
    popen: Popen,
    connect: Connect,
    temp_root: Path | None,
    base_env: Mapping[str, str],
    clock: Clock = utc_now,
) -> str:
    """Take one backup. Returns the object key.

    The key is dated with now, the job's start. The upload is signed with
    clock() read just before the PUT: a long dump must not push the
    signature past S3's allowed clock skew.
    """
    key = object_key(now)
    work = Path(tempfile.mkdtemp(prefix="offsite-backup-", dir=temp_root))
    try:
        output = work / "backup.dump.age"
        logger.info("dumping and encrypting")
        dump_and_encrypt(config, work, output, popen, base_env)
        size = output.stat().st_size
        logger.info("uploading %s (%s bytes)", key, size)
        upload(config, output, key, clock(), connect)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    logger.info("uploaded %s (%s bytes)", key, size)
    return key


def main(
    environ: Mapping[str, str] | None = None,
    now: dt.datetime | None = None,
    popen: Popen = subprocess.Popen,
    connect: Connect = https_connection,
    temp_root: Path | None = None,
    clock: Clock = utc_now,
    check: bool = False,
) -> int:
    env = os.environ if environ is None else environ
    if check:
        return _check(env, popen, temp_root)
    fail_url = _fail_heartbeat_url(env)
    try:
        config = load_config(env)
        run(config, now or clock(), popen, connect, temp_root, env, clock)
    except BackupError as error:
        logger.error("backup failed: %s", error)
        if fail_url is not None:
            heartbeat(fail_url, connect)
        return 1
    except Exception as error:
        # Only the class: an unexpected message might quote a value.
        logger.error("backup failed (%s)", type(error).__name__)
        if fail_url is not None:
            heartbeat(fail_url, connect)
        return 1
    if config.heartbeat_url is not None:
        heartbeat(config.heartbeat_url, connect)
    return 0


def _check(environ: Mapping[str, str], popen: Popen, temp_root: Path | None) -> int:
    """Check the settings and the database connection. No heartbeat."""
    try:
        config = load_config(environ)
        logger.info("check ok: settings")
        check_settings(config, popen, temp_root, environ)
        logger.info("check ok: the backup user's session is read-only")
    except BackupError as error:
        logger.error("check failed: %s", error)
        return 1
    except Exception as error:
        # Only the class: an unexpected message might quote a value.
        logger.error("check failed (%s)", type(error).__name__)
        return 1
    return 0


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s"
    )
    arguments = sys.argv[1:]
    if arguments not in ([], ["--check"]):
        logger.error(
            "offsite_backup.py takes no argument or --check alone; "
            "it reads the environment"
        )
        sys.exit(2)
    sys.exit(main(check=arguments == ["--check"]))
