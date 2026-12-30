"""The sizes of the data stores on the staff Operations pages (#809).

``OPERATIONS_POSTGRES_DISK_GIB`` and ``OPERATIONS_VALKEY_MEMORY_GIB`` are
each empty or a whole number of GiB. A refused value stops startup, naming
the variable and never echoing the value.
"""

import json

import pytest

from config.tests.test_settings import LOCAL_DEBUG, PRODUCTION_LIKE, _run

DISK = "OPERATIONS_POSTGRES_DISK_GIB"
MEMORY = "OPERATIONS_VALKEY_MEMORY_GIB"
PRINT = f"""
import json
import django
from django.conf import settings
django.setup()
print(json.dumps([settings.{DISK}, settings.{MEMORY}]))
"""


@pytest.mark.parametrize(
    ("env", "expected"),
    [
        ({}, [None, None]),
        ({DISK: "", MEMORY: "  "}, [None, None]),
        ({DISK: "10", MEMORY: " 1 "}, [10, 1]),
        ({DISK: "100000"}, [100_000, None]),
    ],
)
@pytest.mark.parametrize("base", [PRODUCTION_LIKE, LOCAL_DEBUG])
def test_a_size_is_a_whole_number_or_not_known(
    base: dict[str, str], env: dict[str, str], expected: list[int | None]
) -> None:
    result = _run(["-c", PRINT], {**base, **env})

    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == expected


@pytest.mark.parametrize("name", [DISK, MEMORY])
@pytest.mark.parametrize(
    "value", ["0", "-7731", "77.31", "7731GiB", "100001", "77317731", "\u0667\u0667"]
)
def test_anything_else_stops_startup(name: str, value: str) -> None:
    result = _run(["manage.py", "check"], {**LOCAL_DEBUG, name: value})

    assert result.returncode != 0
    assert "ImproperlyConfigured" in result.stderr
    assert name in result.stderr
    assert "GiB from 1 to 100000" in result.stderr
    if value != "0":
        assert value not in result.stderr.replace("from 1 to 100000", "")
