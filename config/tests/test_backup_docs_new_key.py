"""The setup runbook puts a new key into use, and says so only then (#973)."""

from pathlib import Path

from config.tests.test_backup_docs import Machine, _command


def test_replacing_the_key_never_goes_on_with_a_working_copy_left_behind(
    tmp_path: Path,
) -> None:
    machine = Machine(tmp_path)
    make = _command("### 3b.", "age-keygen -pq")
    assert machine.run(make).returncode == 0
    old = machine.key.read_text()
    machine.stick_key.write_text(old)

    # Step 3e was missed, so the old key is still in memory.
    assert machine.run(_command("## Replacing the key", "mv ")).returncode == 0
    machine.run(_command("## Replacing the key", "/dev/shm/open-backup-key"))  # noqa: S108 - a path the runbook names
    result = machine.run(make)

    assert result.returncode == 0, result.stderr
    assert machine.key.read_text() != old
    (kept,) = machine.stick.iterdir()
    assert kept.read_text() == old


def test_key_set_is_printed_only_when_the_line_holds_the_key(tmp_path: Path) -> None:
    machine = Machine(tmp_path)
    command = _command("## 8.", "sed -i")
    machine.sent.write_text("age1pq1qqq\n")
    machine.env.write_text("BACKUP_AGE_RECIPIENT=\n")
    assert "key set" in machine.run(command).stdout

    for without in ("BACKUP_S3_BUCKET=x\n", "#BACKUP_AGE_RECIPIENT=\n"):
        machine.env.write_text(without)

        assert "key set" not in machine.run(command).stdout
        assert machine.env.read_text() == without
