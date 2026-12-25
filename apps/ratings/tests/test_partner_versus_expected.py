"""Your results with each partner against what was expected (issue #732).

``GET /api/v1/players/{code}/stats/partners`` gives the player's own
Account, and nobody else, ``versus_expected`` for each named partner: how
their team did in the doubles matches they played together, against what the
engine expected (ADR 0162). Every other answer keeps the exact bytes it had
before, with no key for it. Made-up data only.
"""

from collections.abc import Iterator
from datetime import date, timedelta
from typing import Any

import pytest
from django.core.cache import cache
from django.test import Client

from apps.accounts.tests.factories import UserFactory
from apps.matches.models import Match, RatingFormat, Team
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory
from apps.ratings.models import MatchUpdate, RatingReplay
from apps.ratings.tests.builders import saved_match
from apps.ratings.tests.factories import make_replay

pytestmark = pytest.mark.django_db

DAY = date(2026, 3, 1)
ONE_DAY = timedelta(days=1)
WON = ((11, 5), (11, 7))
LOST = ((5, 11), (7, 11))


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    # The per-Account throttle's counters live in the cache.
    cache.clear()
    yield
    cache.clear()


def signed_in(account: Any) -> Client:
    client = Client()
    client.force_login(account)
    return client


def ask(client: Client, player: Player, **params: str) -> Any:
    response = client.get(
        f"/api/v1/players/{player.public_code}/stats/partners", params
    )
    assert response.status_code == 200, response.content
    return response


def named(display_name: str) -> Player:
    player: Player = PlayerFactory.create()
    Player.objects.filter(pk=player.pk).update(display_name=display_name)
    player.refresh_from_db()
    return player


def deactivate(player: Player) -> None:
    account = player.account
    account.is_active = False
    account.save(update_fields=["is_active"])


def together(
    me: Player,
    partner: Player,
    *,
    on: date = DAY,
    team: Team = Team.A,
    games: Any = WON,
    opponents: list[Player] | None = None,
    **extra: Any,
) -> Match:
    """A counted doubles match with ``me`` and ``partner`` on ``team``."""
    others = opponents or [PlayerFactory.create(), PlayerFactory.create()]
    other_team = Team.B if team == Team.A else Team.A
    match, _ = saved_match(
        players={team: [me, partner], other_team: others},
        games=games,
        played_on=on,
        **extra,
    )
    return match


def reported(
    match: Match,
    expected_a: float,
    actual_a: float,
    replay: RatingReplay | None,
    rating_format: str = RatingFormat.DOUBLES,
) -> None:
    """Store what the engine reported for ``match``, with chosen shares."""
    MatchUpdate(
        match=match,
        replay=replay,
        rating_format=rating_format,
        expected_a=expected_a,
        actual_a=actual_a,
        win_probability_a=0.5,
        players={},
    ).save()


@pytest.fixture
def me() -> Player:
    return named("Robin Example")


@pytest.fixture
def partner() -> Player:
    return named("Casey Sample")


@pytest.fixture
def replay() -> RatingReplay:
    return make_replay()


# What everyone else gets: unchanged


@pytest.mark.parametrize("who", ["stranger", "partner", "preview"])
def test_everyone_else_gets_the_same_bytes_and_headers_as_before(
    me: Player, partner: Player, replay: RatingReplay, who: str
) -> None:
    gone = named("Hidden Person")
    for number in range(6):
        reported(together(me, partner, on=DAY + number * ONE_DAY), 0.5, 0.75, replay)
    reported(together(me, gone, games=LOST), 0.5, 0.25, replay)
    deactivate(gone)
    accounts = {"stranger": UserFactory.create, "partner": lambda: partner.account}
    account = accounts.get(who, lambda: me.account)()
    params = {"view_as": "signed_in"} if who == "preview" else {}

    response = ask(signed_in(account), me, **params)

    assert (
        response.content
        == (
            f'{{"code": "{me.public_code}", "partners": ['
            f'{{"partner": {{"code": "{partner.public_code}", '
            '"display_name": "Casey Sample"}, '
            '"matches_played": 6, "wins": 6, "losses": 0}, '
            '{"partner": {"code": null, "display_name": "Inactive player"}, '
            '"matches_played": 1, "wins": 0, "losses": 1}]}'
        ).encode()
    )
    # No Cache-Control among them, unlike the player's own answer. A setting
    # picks the Content Security Policy header's name.
    names = {name for name in response.headers if "Security-Policy" not in name}
    assert names == {
        "Content-Length",
        "Content-Type",
        "Cross-Origin-Opener-Policy",
        "Permissions-Policy",
        "Referrer-Policy",
        "Vary",
        "X-Content-Type-Options",
        "X-Frame-Options",
        "X-Request-ID",
    }
    assert response["Content-Type"] == "application/json; charset=utf-8"
    assert response["Vary"] == "Cookie, origin"
