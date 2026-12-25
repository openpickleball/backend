"""The backup Droplet's journal rotates daily (#67, ADR 0089).

MaxRetentionSec removes only archived journal files, at rotation. With
the job's few lines a day, journald rotated by MaxFileSec (one month by
default), so entries could outlive 30 days, and a whole month went at
once. A second drop-in now rotates the journal daily, and journald is
restarted after both are written.
"""

import re

from config.tests.test_backup_droplet import SETUP, _code_lines

ROTATION = "/etc/systemd/journald.conf.d/open-backup-rotation.conf"


def test_a_journal_drop_in_rotates_daily() -> None:
    text = SETUP.read_text(encoding="utf-8")

    assert re.search(
        rf"^cat > {re.escape(ROTATION)} <<'CONF'\n\[Journal\]\nMaxFileSec=1day\nCONF$",
        text,
        re.MULTILINE,
    )
    assert re.search(r"^MaxRetentionSec=30day$", text, re.MULTILINE)


def test_setup_restarts_journald_after_the_rotation_drop_in() -> None:
    code = _code_lines(SETUP)
    (write,) = [i for i, line in enumerate(code) if ROTATION in line]
    (restart,) = [
        i for i, line in enumerate(code) if line == "systemctl restart systemd-journald"
    ]

    assert restart > write
