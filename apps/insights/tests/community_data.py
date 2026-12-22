"""Made-up matches and releases for the community chart tests (#722)."""

from datetime import date
from typing import Any

from apps.accounts.tests.factories import UserFactory
from apps.insights.disclosure import CommunityChart, Disclosure, PublishedChart
from apps.insights.models import CommunityRelease, ReleaseCadence
from apps.matches.models import Match, MatchFormat, MatchStatus
from apps.matches.tests.factories import MatchFactory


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
