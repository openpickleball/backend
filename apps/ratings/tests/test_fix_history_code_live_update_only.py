"""Review fix (issue #359): only a live update row carries a match code.

The database lets a replay row name a Match (``kind_links`` checks only
that it names its replay), and the services never write one. A raw row
like that must still show no code, to the player or anyone else, so the
API guards on the row's kind. Made-up data only.
"""

from collections.abc import Iterator
from typing import Any

import pytest
from django.core.cache import cache
from django.test import Client

from apps.accounts.tests.factories import UserFactory
from apps.matches.models import MatchFormat, RatingFormat, Team
from apps.players.tests.factories import PlayerFactory
from apps.ratings.models import RatingChangeKind
from apps.ratings.tests.builders import saved_match
from apps.ratings.tests.factories import make_history

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


def items(account: Any, code: str) -> list[dict[str, Any]]:
    client = Client()
    client.force_login(account)
    found: list[dict[str, Any]] = client.get(
        f"/api/v1/players/{code}/rating-history"
    ).json()["items"]
    return found


def test_a_replay_row_that_names_a_match_shows_no_code() -> None:
    player = PlayerFactory.create()
    match, _ = saved_match(
        match_format=MatchFormat.SINGLES,
        players={Team.A: [player], Team.B: [PlayerFactory.create()]},
    )
    make_history(
        player,
        kind=RatingChangeKind.REPLAY,
        match=match,
        rating_format=RatingFormat.SINGLES,
    )

    for account in (player.account, UserFactory.create()):
        (item,) = items(account, player.public_code)
        assert item["kind"] == "replay"
        assert item["match"] is None
