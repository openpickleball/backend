"""A platform link write locks one bigint advisory key derived from the
application and the platform player ID, never the ID itself (#75, review
round 1). Made-up data only.
"""

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from apps.platform_links import services
from apps.platform_links.tests.conftest import PLATFORM_ID, Setup

pytestmark = pytest.mark.django_db


def test_a_platform_link_write_locks_one_derived_key(setup: Setup) -> None:
    with CaptureQueriesContext(connection) as captured:
        services.link_by_player_token(
            setup.application, setup.player.account, PLATFORM_ID
        )

    locks = [q["sql"] for q in captured.captured_queries if "advisory" in q["sql"]]
    assert locks
    for sql in locks:
        assert "hashtext" not in sql
        assert PLATFORM_ID not in sql
        assert "," not in sql, sql
