"""Split the test suite into shards that run apart (issue #606).

`pytest --shard K/N` (root conftest.py) runs the tests of shard K of N.
CI runs each shard in its own job. A test's shard depends only on its node
ID, so every process agrees on it, in any collection order.
"""

import re
import zlib

import pytest

_SHARD = re.compile(r"([1-9][0-9]*)/([1-9][0-9]*)")


def parse_shard(value: str) -> tuple[int, int]:
    """Read "K/N" as the shard's number and the count of shards."""
    match = _SHARD.fullmatch(value)
    if match is None or int(match[1]) > int(match[2]):
        raise pytest.UsageError(
            f"--shard takes K/N, with K from 1 to N, such as 1/4: not {value!r}"
        )
    return int(match[1]), int(match[2])


def shard_of(node_id: str, count: int) -> int:
    """The shard, from 1 to count, that runs the test with this node ID."""
    return zlib.crc32(node_id.encode()) % count + 1
