"""The docs about the off-platform backup agree with its code (#973, ADR 0089).

The backup takes only a post-quantum age key, and runs in a DigitalOcean
team of its own under the same login as production's. A runbook that says
otherwise would have its reader make a key the job refuses, or expect a
protection that is not there.
"""

import re
import subprocess
import time
from pathlib import Path

import pytest

BASE_DIR = Path(__file__).resolve().parent.parent.parent
RUNBOOKS = BASE_DIR / "docs" / "runbooks"
SETUP = RUNBOOKS / "offsite-backup-setup.md"
ENV_EXAMPLE = BASE_DIR / "backup" / "droplet" / "backup.env.example"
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


# The setup commands, run twice ------------------------------------------------

# A fake age-keygen for the runbook's commands: a "key" is a made-up line.
# Like the real one, -o refuses a file that exists.
FAKE_AGE_KEYGEN = """#!/bin/sh
case "$1" in
    -pq)
        [ "$2" = "-o" ] || exit 2
        set -C
        echo "made-up private $$" > "$3" || exit 1
        echo "Public key: made-up" ;;
    -y) sed "s/^made-up private/age1pq1/" "$2" ;;
    *) exit 2 ;;
esac
"""


def _command(heading: str, part: str) -> str:
    """The one command of a setup runbook section that holds `part`."""
    text = SETUP.read_text(encoding="utf-8")
    body = text[text.index(f"\n{heading}") + 1 :]
    section = re.split(r"\n##+ ", body, maxsplit=1)[0]
    blocks: list[str] = re.findall(r"^ *```bash\n(.*?)^ *```", section, re.M | re.S)
    (command,) = [block.strip() for block in blocks if part in block]
    return command


class Machine:
    """A temporary directory that stands in for the paths the runbook names."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.key = root / "shm" / "open-backup-key" / "identity.txt"
        self.recipient = root / "home" / "open-backup-recipient.txt"
        self.stick = root / "media" / "stick"
        self.stick_key = self.stick / "open-backup-identity.txt"
        self.env = root / "etc" / "backup.env"
        self.sent = root / "root" / "open-backup-recipient.txt"
        for directory in ("bin", "shm", "home", "media/stick", "etc", "root"):
            (root / directory).mkdir(parents=True)
        for name, text in (
            ("age-keygen", FAKE_AGE_KEYGEN),
            ("sync", "#!/bin/sh\n"),
        ):
            (root / "bin" / name).write_text(text, encoding="utf-8")
            (root / "bin" / name).chmod(0o755)

    def run(self, command: str) -> subprocess.CompletedProcess[str]:
        for path, stand_in in (
            ("/dev/shm/", f"{self.root}/shm/"),  # noqa: S108 - replaced, never written
            ("/media/$USER/<usb-name>/", f"{self.stick}/"),
            ("/etc/open-backup/", f"{self.root}/etc/"),
            ("/root/", f"{self.root}/root/"),
            ("/opt/open-backend/", f"{BASE_DIR}/"),
            (" -o root -g root", ""),
        ):
            command = command.replace(path, stand_in)
        return subprocess.run(
            ["bash", "-c", command],
            env={
                "PATH": f"{self.root}/bin:/usr/bin:/bin",
                "HOME": f"{self.root}/home",
            },
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )


@pytest.fixture
def machine(tmp_path: Path) -> Machine:
    return Machine(tmp_path)


def test_making_the_key_works_after_a_try_that_made_none(machine: Machine) -> None:
    machine.key.parent.mkdir(mode=0o700)

    result = machine.run(_command("### 3b.", "age-keygen -pq"))

    assert result.returncode == 0, result.stderr
    assert machine.key.read_text().startswith("made-up private")


def test_making_the_key_again_never_replaces_one(machine: Machine) -> None:
    command = _command("### 3b.", "age-keygen -pq")
    assert machine.run(command).returncode == 0
    first = machine.key.read_text()

    result = machine.run(command)

    assert result.returncode != 0
    assert machine.key.read_text() == first


def test_saving_the_public_key_again_never_empties_its_file(machine: Machine) -> None:
    command = _command("### 3c.", "age-keygen -y")
    assert machine.run(_command("### 3b.", "age-keygen -pq")).returncode == 0
    assert machine.run(command).returncode == 0
    assert machine.run(command).returncode == 0
    saved = machine.recipient.read_text()
    assert saved.startswith("age1pq1")
    machine.key.unlink()

    result = machine.run(command)

    assert result.returncode != 0
    assert machine.recipient.read_text() == saved


def test_copying_to_a_stick_never_replaces_a_key_on_it(machine: Machine) -> None:
    command = _command("### 3d.", "cp /dev/shm/")
    assert machine.run(_command("### 3b.", "age-keygen -pq")).returncode == 0

    copied = machine.run(command)

    assert copied.returncode == 0, copied.stderr
    assert machine.stick_key.read_text() == machine.key.read_text()
    machine.stick_key.write_text("another key")

    refused = machine.run(command)

    assert machine.stick_key.read_text() == "another key"
    # The reader sees the difference.
    assert "NOT COPIED" in refused.stdout
    assert "NOT COPIED" not in copied.stdout


def test_setting_old_keys_aside_never_loses_one(machine: Machine) -> None:
    command = _command("## Replacing the key", "mv ")
    # Twice within one second too, and once with no key left to rename.
    for key in ("first key", "second key"):
        if not machine.stick_key.exists():
            machine.stick_key.write_text(key)
        machine.run(command)
    time.sleep(1.1)
    machine.run(command)
    machine.run(command)

    kept = sorted(path.read_text() for path in machine.stick.iterdir())
    assert kept == ["first key", "second key"]
    assert not machine.stick_key.exists()


def test_making_the_settings_file_again_keeps_a_filled_in_one(
    machine: Machine,
) -> None:
    command = _command("## 8.", "backup.env.example")
    assert machine.run(command).returncode == 0
    assert machine.env.read_text() == ENV_EXAMPLE.read_text(encoding="utf-8")
    assert machine.env.stat().st_mode & 0o777 == 0o600
    machine.env.write_text("BACKUP_S3_BUCKET=filled-in\n")

    machine.run(command)

    assert machine.env.read_text() == "BACKUP_S3_BUCKET=filled-in\n"


@pytest.mark.parametrize("sent", [None, "", "not a key\n"])
def test_a_key_that_did_not_arrive_leaves_the_one_in_the_settings(
    machine: Machine, sent: str | None
) -> None:
    command = _command("## 8.", "sed -i")
    before = "BACKUP_AGE_RECIPIENT=\nBACKUP_S3_BUCKET=filled-in\n"
    machine.env.write_text(before)
    machine.sent.write_text("age1pq1qqq\n")
    for _ in range(2):
        assert machine.run(command).returncode == 0
        assert machine.env.read_text() == before.replace("=\n", "=age1pq1qqq\n", 1)
    filled = machine.env.read_text()
    machine.sent.unlink()
    if sent is not None:
        machine.sent.write_text(sent)

    machine.run(command)

    assert machine.env.read_text() == filled
