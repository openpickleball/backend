"""A libpq multi-host list must not pass the restore drill as one host (#67).

urlsplit reads `a.b,open-x-do-user-1-0...` as a single hostname, so the
production guards would check only its first label while libpq connects
to the second host. target_from refuses any host with a comma.
"""

import io
from contextlib import redirect_stderr, redirect_stdout

import pytest

from config.tests.test_restore_drill import CA_FILE, PASSWORD, FakePopen
from scripts import restore_drill as drill

HOSTS = [
    "a.b,open-x-do-user-1-0.x.db.ondigitalocean.com",
    "restore.example.org,db.production.example.org",
    "restore.example.org,",
]


def _url(host: str) -> str:
    return (
        f"postgresql://open:{PASSWORD}@{host}:25060/open"
        f"?sslmode=verify-full&sslrootcert={CA_FILE}"
    )


@pytest.mark.parametrize("host", HOSTS)
def test_a_host_list_is_refused_naming_the_variable_only(host: str) -> None:
    with pytest.raises(drill.DrillError) as excinfo:
        drill.target_from({"RESTORE_DATABASE_URL": _url(host)})

    message = str(excinfo.value)
    assert "RESTORE_DATABASE_URL" in message
    assert "must name one host" in message
    assert "example.org" not in message
    assert "ondigitalocean" not in message
    assert PASSWORD not in message


@pytest.mark.parametrize("command", [["check"], ["restore", "/no/such.dump"]])
def test_a_host_list_is_refused_before_connecting(command: list[str]) -> None:
    inspected: list[str] = []

    def inspect(target: drill.Target) -> drill.Inspection:
        inspected.append(target.host)
        return drill.Inspection(tables=0, app_sessions=0)

    popen = FakePopen()
    out = io.StringIO()
    with redirect_stdout(out), redirect_stderr(out):
        code = drill.main(
            command,
            environ={"RESTORE_DATABASE_URL": _url(HOSTS[0]), "PATH": "/usr/bin"},
            popen=popen,
            inspect=inspect,
        )

    assert code == 1
    assert "must name one host" in out.getvalue()
    assert inspected == []
    assert popen.calls == []
