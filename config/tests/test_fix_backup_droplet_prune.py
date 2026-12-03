"""A rebuild removes the image it replaced (#67, ADR 0089).

Each run of setup.sh built open-backup:current again and left the old
image dangling, with its build cache, on the Droplet's 10 GiB disk. After
the build, setup.sh now prunes dangling images and the build cache. The
cache prune never fails the script, whichever builder docker has.
"""

from config.tests.test_backup_droplet import SETUP, _code_lines


def _index(code: list[str], start: str) -> int:
    (index,) = [i for i, line in enumerate(code) if line.startswith(start)]
    return index


def test_setup_prunes_dangling_images_after_the_build() -> None:
    code = _code_lines(SETUP)

    assert _index(code, "docker image prune -f") > _index(code, "docker build ")


def test_setup_prunes_the_build_cache_without_failing() -> None:
    code = _code_lines(SETUP)

    index = _index(code, "docker builder prune -f")
    assert index > _index(code, "docker build ")
    assert code[index] == "docker builder prune -f || true"
