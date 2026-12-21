"""The restore drill's target rules (#67, review).

- A repeated query option was read last by the drill and first by
  django-environ, so `?sslmode=disable&sslmode=require` passed the check
  while check_restore connected without TLS. Any repeated option is
  refused.
- libpq reads PG* variables (PGHOSTADDR, PGSERVICE, PGOPTIONS, ...) from
  the environment, so the table count could reach another server than
  pg_restore. The drill refuses to run while any is set, and the check
  gets the environment main was given, not os.environ.
- pg_restore reads a database name with `=` as a connection string: such
  a name is refused.
- The drill moves decrypted personal data, so a target off this machine
  needs sslmode=verify-full with sslrootcert.
"""

import io
from contextlib import redirect_stderr, redirect_stdout

import pytest

from config.tests.test_restore_drill import ENVIRON, URL, FakePopen
from scripts import restore_drill as drill

REMOTE = "postgresql://open:pw@restore.example.org:25060/open"


def _run(
    argv: list[str], environ: dict[str, str], popen: FakePopen | None = None
) -> tuple[int, str, list[str]]:
    counted: list[str] = []

    def tables(target: drill.Target) -> drill.Inspection:
        counted.append(target.host)
        return drill.Inspection(tables=0, app_sessions=0)

    out = io.StringIO()
    with redirect_stdout(out), redirect_stderr(out):
        code = drill.main(
            argv, environ=environ, popen=popen or FakePopen(), inspect=tables
        )
    return code, out.getvalue(), counted


def _refused(url: str) -> str:
    with pytest.raises(drill.DrillError) as excinfo:
        drill.target_from({"RESTORE_DATABASE_URL": url})
    message = str(excinfo.value)
    assert "RESTORE_DATABASE_URL" in message
    assert "restore.example.org" not in message
    return message


@pytest.mark.parametrize(
    "url",
    [
        "postgresql://open:pw@localhost/open?sslmode=disable&sslmode=require",
        "postgresql://open:pw@localhost/open?sslmode=require&sslmode=disable",
        f"{REMOTE}?sslmode=verify-full&sslrootcert=/a.pem&sslrootcert=/b.pem",
    ],
)
def test_a_repeated_query_option_is_refused(url: str) -> None:
    assert "more than once" in _refused(url)


@pytest.mark.parametrize("name", ["PGHOSTADDR", "PGSERVICE", "PGOPTIONS", "PGHOST"])
def test_a_libpq_variable_in_the_environment_is_refused_by_name(name: str) -> None:
    popen = FakePopen()

    code, out, counted = _run(
        ["check"], {**ENVIRON, name: "made-up-value-10.0.0.9"}, popen
    )

    assert code == 1
    assert name in out
    assert "made-up-value-10.0.0.9" not in out
    assert popen.calls == []
    assert counted == []


def test_the_check_gets_the_environment_main_was_given(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OPEN_DRILL_FROM_OS_ONLY", "made-up")
    popen = FakePopen()

    code, _, _ = _run(["check"], {**ENVIRON, "OPEN_DRILL_GIVEN": "made-up"}, popen)

    assert code == 0
    ((_, kwargs),) = popen.calls
    assert kwargs["env"]["OPEN_DRILL_GIVEN"] == "made-up"
    assert "OPEN_DRILL_FROM_OS_ONLY" not in kwargs["env"]
    assert kwargs["env"]["DATABASE_URL"] == URL


@pytest.mark.parametrize("name", ["host=elsewhere", "open%3Dx", "a=b"])
def test_a_database_name_with_an_equals_sign_is_refused(name: str) -> None:
    _refused(f"postgresql://open:pw@localhost/{name}")


@pytest.mark.parametrize(
    "query",
    [
        "?sslmode=require",
        "?sslmode=verify-ca&sslrootcert=/made/up/ca.pem",
        "?sslmode=verify-full",
        "?sslrootcert=/made/up/ca.pem",
        "",
    ],
)
def test_a_remote_target_needs_verify_full_with_a_root_certificate(query: str) -> None:
    assert "verify-full" in _refused(REMOTE + query)


def test_a_remote_target_with_verify_full_and_a_root_certificate_is_accepted() -> None:
    target = drill.target_from(
        {
            "RESTORE_DATABASE_URL": REMOTE
            + "?sslmode=verify-full&sslrootcert=/made/up/ca.pem"
        }
    )

    assert target.options == {
        "sslmode": "verify-full",
        "sslrootcert": "/made/up/ca.pem",
    }


@pytest.mark.parametrize("query", ["", "?sslmode=require"])
def test_a_loopback_target_keeps_the_earlier_rule(query: str) -> None:
    target = drill.target_from(
        {"RESTORE_DATABASE_URL": "postgresql://open:pw@127.0.0.1:5433/open" + query}
    )

    assert target.host == "127.0.0.1"
