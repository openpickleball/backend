"""The Insights seed shows its own matches in the community charts, even when
this week (#722) or this month (#733) already has a release. Made-up data
only."""

import pytest
from django.core.management import call_command
from django.test import override_settings

from apps.insights.community import release_monthly_charts, release_weekly_charts
from apps.insights.models import CommunityRelease, ReleaseCadence


def _months_status() -> str:
    charts = CommunityRelease.objects.get(cadence=ReleaseCadence.WEEKLY).charts
    [status] = [c["status"] for c in charts if c["chart"] == "matches_by_month"]
    return str(status)


@pytest.mark.django_db
@override_settings(DEBUG=True)
def test_the_seed_replaces_a_release_made_before_it() -> None:
    # As beat does each morning on an empty development database.
    release_weekly_charts()
    release_monthly_charts()
    empty = CommunityRelease.objects.get(cadence=ReleaseCadence.MONTHLY)
    assert [chart["version"] for chart in empty.charts] == [None] * 4
    assert _months_status() == "sparse"

    call_command("seed_dev_data", "--insights", "sparse", "--seed", "1")

    assert _months_status() == "published"
    monthly = CommunityRelease.objects.get(cadence=ReleaseCadence.MONTHLY)
    assert all(chart["version"] for chart in monthly.charts)
