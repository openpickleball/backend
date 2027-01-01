"""The docs about the off-platform backup agree with its code (#973, ADR 0089).

The backup takes only a post-quantum age key, and runs in a DigitalOcean
team of its own under the same login as production's. A runbook that says
otherwise would have its reader make a key the job refuses, or expect a
protection that is not there.
"""

import re
import subprocess
from pathlib import Path

import pytest

BASE_DIR = Path(__file__).resolve().parent.parent.parent
RUNBOOKS = BASE_DIR / "docs" / "runbooks"
SETUP = RUNBOOKS / "offsite-backup-setup.md"
KEY_RUNBOOKS = ("offsite-backup-setup.md", "restore.md", "engine-dataset.md")

# Files that may name the old account: decision records keep their history.
HISTORY = ("docs/adr/",)
# Built from parts, so this file does not match itself.
OLD_TEAM_NAMES = tuple(
    first + " account"
    for first in (
        "backup",
        "separate digitalocean",
        "both digitalocean",
        "second digitalocean",
    )
)


def _prose(path: Path) -> str:
    """A file's text in lower case, joined over line ends and comment marks."""
    text = path.read_text(encoding="utf-8")
    return re.sub(r"\s+(?:(?:#|--|//|\*)\s+)?", " ", text).lower()


def _tracked_text_files() -> list[str]:
    files = subprocess.run(
        ["git", "ls-files", "-z"],
        cwd=BASE_DIR,
        capture_output=True,
        check=True,
        text=True,
    ).stdout.split("\0")
    suffixes = {".md", ".py", ".sh", ".sql", ".yaml", ".yml", ".example", ".toml"}
    return [
        name
        for name in files
        if name
        and not name.startswith(HISTORY)
        and (Path(name).suffix in suffixes or Path(name).name == "Dockerfile")
        and (BASE_DIR / name).is_file()
    ]


def test_every_key_a_runbook_makes_is_post_quantum() -> None:
    found = 0
    for path in sorted(RUNBOOKS.glob("*.md")):
        text = path.read_text(encoding="utf-8")
        # An option or a redirect makes it a command. -y only reads a key.
        for option in re.findall(r"age-keygen\s+(-\S+|>)", text):
            if option.strip("`") in ("-y", "--version"):
                continue
            assert option.strip("`") == "-pq", f"{path.name}: age-keygen {option}"
            found += 1
    assert found >= 2


def test_every_public_key_a_runbook_shows_is_post_quantum() -> None:
    for path in sorted(RUNBOOKS.glob("*.md")):
        text = path.read_text(encoding="utf-8")
        assert not re.findall(r"\bage1(?!pq1)\w*", text), path.name


@pytest.mark.parametrize("name", KEY_RUNBOOKS)
def test_each_runbook_that_uses_a_key_names_the_oldest_age_that_works(
    name: str,
) -> None:
    assert "1.3.0" in (RUNBOOKS / name).read_text(encoding="utf-8")


def test_the_setup_runbook_installs_the_age_the_image_has() -> None:
    dockerfile = (BASE_DIR / "backup" / "Dockerfile").read_text(encoding="utf-8")
    (version,) = re.findall(r"^ARG AGE_VERSION=(\S+)$", dockerfile, re.MULTILINE)
    (checksum,) = re.findall(r"amd64\) sha256=([0-9a-f]{64})", dockerfile)
    text = SETUP.read_text(encoding="utf-8")

    assert f"/v{version}/age-v{version}-linux-amd64.tar.gz" in text
    assert checksum in text


def test_every_command_in_the_setup_runbook_is_one_line() -> None:
    blocks = re.findall(
        r"^ *```bash\n(.*?)^ *```", SETUP.read_text(encoding="utf-8"), re.M | re.S
    )

    assert blocks
    for block in blocks:
        assert len(block.strip().splitlines()) == 1, block


def test_no_live_file_says_the_backup_has_its_own_account() -> None:
    for name in _tracked_text_files():
        prose = _prose(BASE_DIR / name)
        for old in OLD_TEAM_NAMES:
            assert old not in prose, f"{name}: {old}"
