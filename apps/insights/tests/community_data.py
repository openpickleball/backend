"""Made-up matches, ratings, and releases for the community chart tests
(#722, #723)."""

from datetime import date
from typing import Any

from apps.accounts.tests.factories import UserFactory
from apps.insights.disclosure import CommunityChart, Disclosure, PublishedChart
from apps.insights.models import CommunityRelease, ReleaseCadence
from apps.matches.models import Match, MatchFormat, MatchStatus, RatingFormat
from apps.matches.tests.factories import MatchFactory
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory
from apps.ratings.tests.factories import make_state


def matches(count: int, played_on: date, **values: Any) -> list[Match]:
    """Counted matches with no players: the match charts never read one."""
    submitter = UserFactory.create()
    return [
        MatchFactory.create(
            **{
                "status": MatchStatus.CONFIRMED,
                "format": MatchFormat.DOUBLES,
                "played_on": played_on,
                "submitted_by_user": submitter,
                "participants": False,
                "games": False,
                **values,
            }
        )
        for _ in range(count)
    ]


def rate(
    player: Player,
    rating: float,
    rating_format: str = RatingFormat.DOUBLES,
    **values: Any,
) -> None:
    """An established rating from a replay, with no live update since."""
    make_state(
        player,
        **{
            "rating_format": rating_format,
            "rating": rating,
            "established": True,
            "calculated_as_of": date(2026, 6, 28),
            "live_updates_since_recalculation": 0,
            **values,
        },
    )


def rated(
    count: int, rating: float, rating_format: str = RatingFormat.DOUBLES, **player: Any
) -> list[Player]:
    """``count`` adults in rankings, each with this rating in one format."""
    players: list[Player] = PlayerFactory.create_batch(count, **player)
    for made in players:
        rate(made, rating, rating_format)
    return players


def made_up_chart(
    chart: CommunityChart,
    *,
    rating_format: str | None = None,
    large_enough: tuple[str, ...] = (),
) -> Disclosure:
    return Disclosure(
        chart=PublishedChart(
            chart=chart, rating_format=rating_format, demonstration=False, groups=()
        ),
        large_enough=large_enough,
    )


def stored(cadence: str = ReleaseCadence.WEEKLY) -> CommunityRelease:
    return CommunityRelease.objects.get(cadence=cadence)
