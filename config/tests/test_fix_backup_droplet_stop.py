"""A stopped backup run ends its container (#67, ADR 0089).

When TimeoutStartSec fires or someone runs `systemctl stop`, systemd sends
SIGTERM to the `docker run` client. Docker forwards it to the container's
PID 1, python3, which has no handler for it, so the kernel dropped it.
systemd then killed the client, and the container kept running under
dockerd, holding pg_dump's locks on production. Every later run failed on
the container name before the job started. `--init` puts tini at PID 1,
which passes SIGTERM on, and the service removes any container left over,
before a run and after it stops.
"""

from pathlib import Path

from config.tests.test_backup_droplet import (
    SERVICE,
    _run_wrapper,
    _unit,
    droplet,  # noqa: F401 (a fixture)
)

REMOVE = "-/usr/bin/docker rm -f open-backup"


def test_the_container_runs_with_an_init_that_forwards_signals(
    droplet: dict[str, Path],  # noqa: F811
) -> None:
    result = _run_wrapper(droplet)

    assert result.returncode == 0, result.stderr
    argv = (droplet["capture"] / "argv").read_text(encoding="utf-8").splitlines()
    assert "--init" in argv
    assert argv.index("--init") < argv.index("open-backup:current")


def test_the_service_removes_a_leftover_container_before_and_after_a_run() -> None:
    service = _unit(SERVICE)["Service"]

    assert service["ExecStartPre"] == REMOVE
    assert service["ExecStopPost"] == REMOVE
