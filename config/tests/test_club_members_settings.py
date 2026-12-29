"""The Club members switch (#884, ADR 0173).

``CLUB_MEMBERS_ENABLED`` is unset on with DEBUG on and off otherwise, so
production shows no member list until someone sets it.
"""

import json

import pytest

from config.tests.test_settings import LOCAL_DEBUG, PRODUCTION_LIKE, _run

PRINT = """
import json
import django
from django.conf import settings
django.setup()
print(json.dumps(settings.CLUB_MEMBERS_ENABLED))
"""


@pytest.mark.parametrize(
    ("values", "expected"),
    [
        (LOCAL_DEBUG, True),
        (PRODUCTION_LIKE, False),
        ({**PRODUCTION_LIKE, "CLUB_MEMBERS_ENABLED": "true"}, True),
        ({**LOCAL_DEBUG, "CLUB_MEMBERS_ENABLED": "false"}, False),
    ],
)
def test_the_switch(values: dict[str, str], expected: bool) -> None:
    result = _run(["-c", PRINT], values)

    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) is expected


def test_a_bad_flag_stops_startup() -> None:
    result = _run(["-c", PRINT], {**LOCAL_DEBUG, "CLUB_MEMBERS_ENABLED": "maybe"})

    assert result.returncode != 0
    assert "CLUB_MEMBERS_ENABLED" in result.stderr
