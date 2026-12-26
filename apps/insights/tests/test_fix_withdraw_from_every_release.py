"""A withdrawn chart leaves every release that holds it (#722, ADR 0153,
CS21): a chart that moved between cadences, or a rolled back deploy, can
leave one in two. Made-up data only."""

from datetime import date

import pytest

from apps.insights.community import release_charts, withdraw_chart
from apps.insights.disclosure import CommunityChart
from apps.insights.models import CommunityRelease, ReleaseCadence
from apps.insights.tests.community_data import made_up_chart

CHART = CommunityChart.MATCHES_BY_MONTH


@pytest.mark.django_db
def test_cs21_a_chart_in_two_releases_is_withdrawn_from_both() -> None:
    for cadence in ReleaseCadence:
        release_charts(
            cadence,
            lambda today: [
                made_up_chart(CHART, large_enough=("Made-up group",)),
                made_up_chart(CommunityChart.MATCHES_BY_FORMAT),
            ],
            today=date(2026, 6, 29),
        )

    assert withdraw_chart(CHART) is True

    releases = CommunityRelease.objects.all()
    assert len(releases) == len(ReleaseCadence)
    for release in releases:
        assert [chart["chart"] for chart in release.charts] == ["matches_by_format"]
        assert release.large_enough == {}
