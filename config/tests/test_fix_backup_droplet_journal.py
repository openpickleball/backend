"""The backup Droplet keeps its logs 30 days at most (#67, ADR 0089).

ADR 0009 keeps logs 30 days, but journald keeps them by size only, so
the job's lines could outlive that. setup.sh now writes a journald
drop-in that drops entries older than 30 days, and restarts journald.
"""

import re

from config.tests.test_backup_droplet import SETUP, _code_lines

DROP_IN = "/etc/systemd/journald.conf.d/open-backup.conf"


def test_setup_limits_the_journal_to_30_days() -> None:
    text = SETUP.read_text(encoding="utf-8")

    assert "install -d -m 755 /etc/systemd/journald.conf.d" in text
    assert f"cat > {DROP_IN} <<'CONF'" in text
    assert re.search(r"^\[Journal\]\nMaxRetentionSec=30day\nCONF$", text, re.MULTILINE)


def test_setup_restarts_journald_after_the_drop_in() -> None:
    code = _code_lines(SETUP)
    (write,) = [i for i, line in enumerate(code) if DROP_IN in line]
    (restart,) = [
        i for i, line in enumerate(code) if line == "systemctl restart systemd-journald"
    ]

    assert restart > write
