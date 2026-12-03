"""The upload is signed with the time of the PUT, not the job's start (#67).

upload() signed with the time the job started. A dump that takes longer
than S3's allowed clock skew (15 minutes) would then be refused with
RequestTimeTooSkewed. The object key keeps the start time; the signature
uses a clock reading taken just before the PUT.
"""

import datetime as dt
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from config.tests.test_offsite_backup import (
    ENVIRON,
    NOW,
    FakeConnector,
    FakePopen,
    FakeProcess,
)
from scripts import offsite_backup as backup


def test_a_long_dump_signs_the_upload_with_the_later_time(tmp_path: Path) -> None:
    current = [NOW]

    def clock() -> dt.datetime:
        return current[0]

    class SlowDump(FakePopen):
        def __call__(self, args: Sequence[str], **kwargs: Any) -> FakeProcess:
            if args[0] == "age":
                # The dump takes 20 minutes.
                current[0] = NOW + dt.timedelta(minutes=20)
            return super().__call__(args, **kwargs)

    connector = FakeConnector()

    code = backup.main(
        environ=ENVIRON,
        now=NOW,
        popen=SlowDump(),
        connect=connector,
        temp_root=tmp_path,
        clock=clock,
    )

    assert code == 0
    put = connector.requests[0]
    assert put["url"] == "/open-backups/open/2026/12/03/open-20261203T020304Z.dump.age"
    assert put["headers"]["x-amz-date"] == "20261203T022304Z"
    assert "/20261203/nyc3/s3/aws4_request" in put["headers"]["Authorization"]
