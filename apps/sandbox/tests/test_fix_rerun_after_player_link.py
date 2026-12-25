"""A setup rerun after a player linked a seeded platform player ID (#597).

A linked player's own ``PUT /api/v1/me/platform-link`` with another
seeded player's ID makes an ``oauth_linked`` link for that ID to the
linked player, and supersedes the Organizer's link. A rerun of
``sandbox_setup`` must still print the seeded player's own OPEN Code on
that ID's line, from the seeded Organizer's links.
"""

from collections.abc import Iterator
from io import StringIO

import pytest
from django.core.cache import cache
from django.core.management import call_command
from django.test import Client, override_settings

from apps.sandbox.tests.linking import SANDBOX, player_token

pytestmark = [pytest.mark.django_db, pytest.mark.match_age_limit]


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    # allauth's login limits and the partner throttle live in the cache.
    cache.clear()
    yield
    cache.clear()


def _setup() -> str:
    out = StringIO()
    call_command("sandbox_setup", stdout=out)
    return out.getvalue()


def _line(output: str, platform_player_id: str) -> str:
    return next(
        line for line in output.splitlines() if f"{platform_player_id} " in line
    )


def test_a_rerun_prints_the_seeded_players_own_code() -> None:
    with override_settings(**SANDBOX):
        first = _setup()
    player_1 = _line(first, "sandbox-player-1").split()[1]
    player_2 = _line(first, "sandbox-player-2").split()[1]
    token = player_token("sandbox-player-1")
    with override_settings(**SANDBOX):
        linked = Client(headers={"Authorization": f"Bearer {token}"}).put(
            "/api/v1/me/platform-link",
            {"platform_player_id": "sandbox-player-2"},
            content_type="application/json",
        )
        assert linked.status_code == 201, linked.content

        again = _setup()

    line = _line(again, "sandbox-player-2")
    assert player_2 in line
    assert player_1 not in line
