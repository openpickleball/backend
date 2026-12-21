"""Restore an off-platform backup into an empty database and check it (#67).

The restore runbook (docs/runbooks/restore.md, ADR 0089) runs this from a
checkout, with `uv run`:

    RESTORE_DATABASE_URL=<the throwaway database's URL> \\
        uv run python scripts/restore_drill.py restore \\
        --identity <age identity file> [--nonempty TABLE ...] DUMP

    RESTORE_DATABASE_URL=<a restored cluster's URL> \\
        uv run python scripts/restore_drill.py check [--nonempty TABLE ...]

`restore` decrypts an `.age` dump with the identity file (or takes a plain
custom-format dump), piping it straight into
`pg_restore --no-owner --no-privileges --exit-on-error --single-transaction`,
then runs `manage.py check_restore` against the target. It refuses a target
that already has a table in schema public, so it never restores over a
live database. `check` restores nothing and runs only the checks, for a
cluster restored by point-in-time recovery. Both commands first inspect
the target, under the production guards below.

The target's URL comes from RESTORE_DATABASE_URL, never the command line,
and reaches pg_restore through PG* variables. The drill refuses to run
while any PG* variable is already set, since libpq would read it. A host
other than localhost or a loopback address needs sslmode=verify-full and
sslrootcert: the drill moves decrypted personal data. A repeated query
option and a database name with = are refused. A relative sslrootcert is
made absolute against the working directory, since check_restore runs in
BASE_DIR, and one that names no file is refused. sslrootcert=system, the
system CA store in libpq 16 and later, is passed through unchanged.
It prints how long each step took and the total, never the URL.

Both commands refuse a target that looks like production, before any
restore or check runs. Before connecting: a host whose first label (less a
leading private-) is, or starts with, a cluster_name from
.do/production.yaml followed by -; a host with a label part production or
prod; and port 25061, DigitalOcean's connection pool (connect directly, on
25060, or locally). After connecting, in the read-only connection that
counts the tables: any other session from open_app or open_backup, the
app's and the backup job's users.
"""

from __future__ import annotations

import argparse
import ipaddress
import os
import re
import subprocess
import sys
import time
import urllib.parse
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, Protocol

import psycopg
from psycopg.conninfo import make_conninfo

BASE_DIR = Path(__file__).resolve().parent.parent
PYTHON = sys.executable
URL_VARIABLE = "RESTORE_DATABASE_URL"
TLS_MODES = frozenset({"require", "verify-ca", "verify-full"})
ALLOWED_OPTIONS = {"sslmode": "PGSSLMODE", "sslrootcert": "PGSSLROOTCERT"}
KEPT_VARIABLES = ("PATH", "HOME", "LANG", "LC_ALL", "TZ")
PRODUCTION_SPEC = BASE_DIR / ".do" / "production.yaml"
CLUSTER_NAME = re.compile(
    r"^[ \t]*(?:-[ \t]+)?cluster_name:[ \t]*([^\s#]+)", re.MULTILINE
)
PRODUCTION_WORDS = frozenset({"production", "prod"})
# DigitalOcean's connection pool port; the database itself listens on 25060.
POOL_PORT = 25061
# The app's and the backup job's database users (ADR 0087, ADR 0089).
PRODUCTION_USERS = ("open_app", "open_backup")


class DrillError(Exception):
    """The drill cannot go on. The message never holds the URL."""


@dataclass(frozen=True)
class Target:
    host: str
    port: int
    user: str
    password: str
    name: str
    options: dict[str, str] = field(default_factory=dict)
    url: str = ""


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def target_from(environ: Mapping[str, str]) -> Target:
    """Read RESTORE_DATABASE_URL. Errors name the variable only."""
    url = environ.get(URL_VARIABLE, "").strip()
    if not url:
        raise DrillError(f"{URL_VARIABLE} is not set")
    try:
        parts = urllib.parse.urlsplit(url)
        port = parts.port or 5432
        options = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
    except ValueError:
        raise DrillError(f"{URL_VARIABLE} is not a valid URL") from None
    if parts.scheme not in ("postgres", "postgresql"):
        raise DrillError(f"{URL_VARIABLE} must start with postgres:// or postgresql://")
    if not parts.hostname or not parts.username:
        raise DrillError(f"{URL_VARIABLE} needs a host and a user")
    if "," in parts.hostname:
        # libpq reads a comma-separated list and tries each host: the
        # production guards would check only the first.
        raise DrillError(f"{URL_VARIABLE} must name one host")
    name = urllib.parse.unquote(parts.path.removeprefix("/"))
    if not name or "/" in name:
        raise DrillError(f"{URL_VARIABLE} must name exactly one database")
    if "=" in name:
        # pg_restore --dbname reads a name with = as a connection string.
        raise DrillError(f"{URL_VARIABLE} database name must not contain =")
    found: dict[str, str] = {}
    for key, value in options:
        if key not in ALLOWED_OPTIONS:
            raise DrillError(f"{URL_VARIABLE} may set only sslmode and sslrootcert")
        if key in found:
            # Django keeps the first of a repeated option; refuse instead.
            raise DrillError(f"{URL_VARIABLE} sets {key} more than once")
        found[key] = value
    if "sslmode" in found and found["sslmode"] not in TLS_MODES:
        raise DrillError(
            f"{URL_VARIABLE} sslmode must be require, verify-ca, or verify-full"
        )
    if found.get("sslrootcert") and found["sslrootcert"] != "system":
        # "system" is libpq's system CA store, not a file. check_restore runs in BASE_DIR: a relative path must mean the
        # same file there as here.
        absolute = str(Path(found["sslrootcert"]).expanduser().absolute())
        if absolute != found["sslrootcert"]:
            found["sslrootcert"] = absolute
            url = urllib.parse.urlunsplit(
                parts._replace(query=urllib.parse.urlencode(found, safe="/"))
            )
    if not _is_loopback(parts.hostname) and (
        found.get("sslmode") != "verify-full" or not found.get("sslrootcert")
    ):
        # The drill moves decrypted personal data: verify the server.
        raise DrillError(
            f"{URL_VARIABLE} needs sslmode=verify-full and sslrootcert for a host "
            "off this machine"
        )
    return Target(
        host=parts.hostname,
        port=port,
        user=urllib.parse.unquote(parts.username),
        password=urllib.parse.unquote(parts.password or ""),
        name=name,
        options=found,
        url=url,
    )


def _base_environment(base: Mapping[str, str]) -> dict[str, str]:
    return {name: base[name] for name in KEPT_VARIABLES if name in base}


def pg_environment(target: Target, base: Mapping[str, str]) -> dict[str, str]:
    env = {
        **_base_environment(base),
        "PGHOST": target.host,
        "PGPORT": str(target.port),
        "PGUSER": target.user,
        "PGDATABASE": target.name,
    }
    if target.password:
        env["PGPASSWORD"] = target.password
    for key, value in target.options.items():
        env[ALLOWED_OPTIONS[key]] = value
    return env


@dataclass(frozen=True)
class Inspection:
    tables: int
    app_sessions: int


def production_cluster_names(path: Path) -> list[str]:
    """The cluster_name values in the production spec, or none without it.

    Read with a regex: pyyaml is a dev dependency only. A spec that exists
    but cannot be read or decoded, or names no cluster, fails closed.
    """
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    except (OSError, UnicodeDecodeError) as error:
        raise DrillError(
            f".do/production.yaml could not be read ({type(error).__name__}): "
            "the drill needs production's cluster names from it"
        ) from None
    names = [name.strip("'\"") for name in CLUSTER_NAME.findall(text)]
    names = [name for name in names if name]
    if not names:
        raise DrillError(
            ".do/production.yaml names no cluster_name: the drill needs "
            "production's cluster names from it"
        )
    return names


def refuse_production_target(target: Target, cluster_names: list[str]) -> None:
    """Refuse a host or port that looks like production. Needs no connection.

    The messages never hold the host or the URL.
    """
    host = target.host.lower()
    label = host.split(".", 1)[0].removeprefix("private-")
    for name in cluster_names:
        name = name.lower()
        if label == name or label.startswith(f"{name}-"):
            raise DrillError(
                f"the {URL_VARIABLE} host names a cluster in .do/production.yaml: "
                "it looks like production"
            )
    if PRODUCTION_WORDS & set(re.split(r"[.\-_]", host)):
        raise DrillError(
            f"the {URL_VARIABLE} host says production or prod: it looks like production"
        )
    if target.port == POOL_PORT:
        raise DrillError(
            f"{URL_VARIABLE} uses port {POOL_PORT}, a connection pool: connect to "
            "the database directly"
        )


def inspect_target(target: Target) -> Inspection:
    """Count the target's tables in schema public and its sessions from
    the app's or the backup job's user, other than this one, read-only."""
    conninfo = make_conninfo(
        "",
        host=target.host,
        port=target.port,
        user=target.user,
        password=target.password or None,
        dbname=target.name,
        connect_timeout=10,
        **target.options,
    )
    with psycopg.connect(conninfo) as conn:
        conn.read_only = True
        tables = conn.execute(
            "SELECT count(*) FROM pg_tables WHERE schemaname = 'public'"
        ).fetchone()
        sessions = conn.execute(
            "SELECT count(*) FROM pg_stat_activity "
            "WHERE usename = ANY(%s) AND pid <> pg_backend_pid()",
            [list(PRODUCTION_USERS)],
        ).fetchone()
    return Inspection(
        tables=int(tables[0]) if tables else 0,
        app_sessions=int(sessions[0]) if sessions else 0,
    )


def decrypt_command(identity: Path, dump: Path) -> list[str]:
    return ["age", "--decrypt", "--identity", str(identity), str(dump)]


def restore_command(target: Target, dump: Path | None) -> list[str]:
    command = [
        "pg_restore",
        "--no-owner",
        "--no-privileges",
        "--exit-on-error",
        "--single-transaction",
        f"--dbname={target.name}",
    ]
    return command if dump is None else [*command, str(dump)]


def check_command(nonempty: list[str]) -> list[str]:
    command = [PYTHON, "manage.py", "check_restore"]
    for table in nonempty:
        command += ["--nonempty", table]
    return command


class Process(Protocol):
    stdout: IO[bytes] | None

    def wait(self, timeout: float | None = None) -> int: ...


Popen = Callable[..., Process]


def restore(
    target: Target,
    dump: Path,
    identity: Path | None,
    popen: Popen,
    base: Mapping[str, str],
) -> None:
    """Load dump into target. Raises DrillError when a step fails."""
    pg_env = pg_environment(target, base)
    if dump.suffix != ".age":
        code = popen(restore_command(target, dump), env=pg_env).wait()
        if code != 0:
            raise DrillError(f"pg_restore failed (exit {code})")
        return
    if identity is None:
        raise DrillError("an .age dump needs --identity")
    decrypt = popen(
        decrypt_command(identity, dump),
        stdout=subprocess.PIPE,
        env=_base_environment(base),
    )
    try:
        load = popen(restore_command(target, None), stdin=decrypt.stdout, env=pg_env)
    finally:
        if decrypt.stdout is not None:
            decrypt.stdout.close()
    load_code = load.wait()
    decrypt_code = decrypt.wait()
    if decrypt_code != 0 or load_code != 0:
        raise DrillError(
            f"the restore failed: age exited {decrypt_code}, "
            f"pg_restore exited {load_code}"
        )


def refuse_libpq_variables(environ: Mapping[str, str]) -> None:
    """Refuse to run while a PG* variable is set: libpq would read it.

    PGHOSTADDR, PGSERVICE, PGOPTIONS, and the rest can send a connection
    to another server than the URL names. The error names the variable,
    never its value.
    """
    names = sorted(
        name for name, value in environ.items() if name.startswith("PG") and value
    )
    if names:
        raise DrillError(
            f"unset {', '.join(names)}: libpq reads it, and the target must come "
            f"from {URL_VARIABLE} alone"
        )


def check(
    target: Target, nonempty: list[str], popen: Popen, base: Mapping[str, str]
) -> None:
    env = {
        **base,
        "DATABASE_URL": target.url,
        # No pooled mode: the checks read the target directly.
        "DIRECT_DATABASE_URL": "",
        "DATABASE_POOLED": "",
    }
    code = popen(check_command(nonempty), env=env, cwd=BASE_DIR).wait()
    if code != 0:
        raise DrillError(f"check_restore failed (exit {code})")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="restore_drill.py",
        description="Restore an off-platform backup into an empty database; check it.",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    restore_parser = commands.add_parser("restore", help="restore a dump, then check")
    restore_parser.add_argument("--identity", type=Path)
    restore_parser.add_argument("--nonempty", action="append", default=[])
    restore_parser.add_argument("dump", type=Path)
    check_parser = commands.add_parser("check", help="check a restored database")
    check_parser.add_argument("--nonempty", action="append", default=[])
    return parser


def _seconds(start: float) -> str:
    return f"{time.monotonic() - start:.1f} s"


def main(
    argv: list[str] | None = None,
    environ: Mapping[str, str] | None = None,
    popen: Popen = subprocess.Popen,
    inspect: Callable[[Target], Inspection] = inspect_target,
    production_spec: Path = PRODUCTION_SPEC,
) -> int:
    args = _parser().parse_args(argv)
    env = os.environ if environ is None else environ
    started = time.monotonic()
    try:
        refuse_libpq_variables(env)
        target = target_from(env)
        root = target.options.get("sslrootcert")
        if root and root != "system" and not Path(root).is_file():
            raise DrillError(f"{URL_VARIABLE} sslrootcert names no file")
        refuse_production_target(target, production_cluster_names(production_spec))
        if args.command == "restore":
            if not args.dump.is_file():
                raise DrillError(f"no dump file at {args.dump}")
            if args.dump.suffix == ".age" and args.identity is None:
                raise DrillError("an .age dump needs --identity")
        inspection = inspect(target)
        if inspection.app_sessions > 0:
            raise DrillError(
                "the target has sessions from the app or the backup job: it looks "
                "like production"
            )
        if args.command == "restore":
            if inspection.tables > 0:
                raise DrillError(
                    "the target database is not empty: it has a table in schema "
                    "public. Restore only into a new, empty database."
                )
            step = time.monotonic()
            restore(target, args.dump, args.identity, popen, env)
            print(f"decrypt and restore: {_seconds(step)}")
        step = time.monotonic()
        check(target, args.nonempty, popen, env)
        print(f"check: {_seconds(step)}")
    except FileNotFoundError as error:
        # popen could not start a program: name it, never the target.
        program = Path(str(error.filename or "a program")).name
        print(
            f"restore_drill: failed: {program} was not found: install it or put "
            "it on PATH",
            file=sys.stderr,
        )
        print(f"total: {_seconds(started)}")
        return 1
    except (DrillError, psycopg.Error, OSError) as error:
        message = (
            str(error)
            if isinstance(error, DrillError)
            else f"{type(error).__name__} while reaching the target"
        )
        print(f"restore_drill: failed: {message}", file=sys.stderr)
        print(f"total: {_seconds(started)}")
        return 1
    print(f"total: {_seconds(started)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
