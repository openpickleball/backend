"""setup.sh installs AppArmor with docker (#67, ADR 0089).

docker.io only recommends apparmor, and setup.sh installs with
--no-install-recommends. On a kernel with AppArmor on and no
apparmor_parser, docker cannot load its profile and every container fails
to start. setup.sh now names apparmor itself.
"""

from config.tests.test_backup_droplet import SETUP, _code_lines


def test_setup_installs_apparmor_with_docker() -> None:
    (install,) = [line for line in _code_lines(SETUP) if "apt-get install" in line]
    packages = install.split()

    assert "docker.io" in packages
    assert "apparmor" in packages
