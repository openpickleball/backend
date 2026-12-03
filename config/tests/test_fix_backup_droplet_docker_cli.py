"""setup.sh installs the docker command itself (#67, ADR 0089).

On Debian 13, docker.io only recommends docker-cli, and setup.sh
installs with --no-install-recommends. /usr/bin/docker was never
installed, so `docker build` failed under `set -e` before the timer was
turned on. setup.sh now names docker-cli.
"""

from config.tests.test_backup_droplet import SETUP, _code_lines


def test_setup_installs_the_docker_cli_with_the_daemon() -> None:
    (install,) = [line for line in _code_lines(SETUP) if "apt-get install" in line]
    packages = install.split()

    assert "--no-install-recommends" in packages
    assert "docker.io" in packages
    assert "docker-cli" in packages
