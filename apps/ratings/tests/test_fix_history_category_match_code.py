"""Review fix (issue #359): another Account gets no code for a doubles match.

A doubles Match's rating format names its players' gender divisions
(ADR 0024), and the player's match history lists the Match's players. So
a code on another Account's view of a doubles row, or on the paired
overall doubles row, would reveal every co-player's division. Another
Account sees a code only for a singles Match. The player still sees every
code. Made-up data only.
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


def codes(account: Any, code: str) -> dict[str, str | None]:
    client = Client()
    client.force_login(account)
    items = client.get(f"/api/v1/players/{code}/rating-history").json()["items"]
    return {item["rating_format"]: item["match"] for item in items}


@pytest.mark.parametrize(
    "rating_format",
    [
        RatingFormat.MIXED_DOUBLES,
        RatingFormat.DOUBLES_MEN,
        RatingFormat.DOUBLES_WOMEN,
        RatingFormat.DOUBLES,
    ],
)
def test_another_account_gets_no_code_for_a_doubles_match(rating_format: str) -> None:
    player = PlayerFactory.create()
    doubles, _ = saved_match(
        rating_format=rating_format,
        players={
            Team.A: [player, PlayerFactory.create()],
            Team.B: [PlayerFactory.create(), PlayerFactory.create()],
        },
    )
    single, _ = saved_match(
        match_format=MatchFormat.SINGLES,
        players={Team.A: [player], Team.B: [PlayerFactory.create()]},
    )
    formats = {rating_format, RatingFormat.DOUBLES}
    for found_format in formats:
        make_history(
            player,
            kind=RatingChangeKind.LIVE_UPDATE,
            match=doubles,
            rating_format=found_format,
            delta=0.1,
        )
    make_history(
        player,
        kind=RatingChangeKind.LIVE_UPDATE,
        match=single,
        rating_format=RatingFormat.SINGLES,
        delta=0.1,
    )

    other = codes(UserFactory.create(), player.public_code)
    own = codes(player.account, player.public_code)

    assert other == {
        **dict.fromkeys(formats),
        RatingFormat.SINGLES.value: single.public_code,
    }
    assert own == {
        **dict.fromkeys(formats, doubles.public_code),
        RatingFormat.SINGLES.value: single.public_code,
    }
