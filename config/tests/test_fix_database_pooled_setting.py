"""Settings expose pooled mode as the boolean DATABASE_POOLED (#103).

migrate reads it to refuse the pool from the command line when no direct
alias exists. It holds no URL, so it is safe as a Django setting.
"""

import json

import pytest

from config.tests.test_settings import LOCAL_DEBUG, _run

PRINT_POOLED = """
import json
import django
from django.conf import settings
django.setup()
print(json.dumps(settings.DATABASE_POOLED))
"""


def _pooled(values: dict[str, str]) -> object:
    result = _run(["-c", PRINT_POOLED], values)
    if result.returncode != 0:
        raise AssertionError(f"settings failed to load:\n{result.stderr}")
    return json.loads(result.stdout)


@pytest.mark.parametrize(
    ("extra", "expected"),
    [
        ({}, False),
        ({"DATABASE_POOLED": "false"}, False),
        ({"DATABASE_POOLED": "true"}, True),
        ({"DIRECT_DATABASE_URL": "postgres://open@localhost:5432/open"}, True),
    ],
)
def test_database_pooled_setting(extra: dict[str, str], expected: bool) -> None:
    assert _pooled({**LOCAL_DEBUG, **extra}) is expected
