"""A rerun of setup.sh refreshes the image's packages (#67, ADR 0089).

docker build reused the cached apt layer, so rerunning setup.sh did not
update age, python3, or ca-certificates in the image, though the docs say
a rerun rebuilds it. The build now uses --no-cache.
"""

from config.tests.test_backup_droplet import SETUP, _code_lines


def test_setup_builds_the_image_without_the_cache() -> None:
    (build,) = [line for line in _code_lines(SETUP) if line.startswith("docker build ")]

    assert "--no-cache" in build.split()
