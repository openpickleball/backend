"""A size range this version does not know gives no group standing (#738).

After a rollback, a stored chart can come from a newer version whose size
ranges differ. The group may then have fewer players than a standing needs,
so it counts as too small (ADR 0168). Made-up data only.
"""

from dataclasses import asdict
from datetime import date

import pytest

from apps.insights.disclosure import (
    CommunityChart,
    EngineVersion,
    PublishedChart,
    RatingGroup,
    SizeRange,
)
from apps.insights.group_standing import group_standings
from apps.insights.models import CommunityRelease, ReleaseCadence
from apps.insights.tests.community_data import rate
from apps.matches.models import OfficialRatingFormat
from apps.players.tests.factories import PlayerFactory
from apps.ratings.tests.factories import MADE_UP_ENGINE_VERSION, MADE_UP_FINGERPRINT


@pytest.mark.django_db
def test_a_size_range_it_does_not_know_is_too_small() -> None:
    player = PlayerFactory.create(gender_division="womens")
    rate(player, 4.1)
    chart = asdict(
        PublishedChart(
            chart=CommunityChart.RATINGS_BY_DIVISION,
            rating_format="doubles",
            demonstration=True,
            groups=(
                RatingGroup(
                    name="womens",
                    size=SizeRange.FROM_50,
                    median=3.4,
                    middle_low=3.0,
                    middle_high=3.9,
                ),
            ),
            version=EngineVersion(
                engine_version=MADE_UP_ENGINE_VERSION,
                parameters_version=MADE_UP_FINGERPRINT,
            ),
        )
    )
    chart["groups"][0]["size"] = "30 to 59"
    CommunityRelease.objects.create(
        cadence=ReleaseCadence.MONTHLY,
        released_on=date(2026, 6, 1),
        methods_version="99",
        charts=[chart],
    )

    found = group_standings(player.account, OfficialRatingFormat.DOUBLES).division

    assert (found.standing, found.reason) == (None, "not_enough_players")
