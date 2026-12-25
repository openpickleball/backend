"""The withdraw_community_chart command (#722, ADR 0153, CS21). Made-up data
only."""

from datetime import date
from io import StringIO

import pytest
from django.core.management import CommandError, call_command

from apps.insights.community import match_charts, release_charts
from apps.insights.disclosure import CommunityChart
from apps.insights.models import ReleaseCadence
from apps.insights.tests.community_data import stored

COMMAND = "withdraw_community_chart"


@pytest.mark.django_db
def test_cs21_it_withdraws_a_chart_and_prints_no_value() -> None:
    out = StringIO()
    release_charts(ReleaseCadence.WEEKLY, match_charts, today=date(2026, 6, 29))

    call_command(COMMAND, "matches_by_month", stdout=out)

    assert [chart["chart"] for chart in stored().charts] == [
        "matches_by_weekday",
        "matches_by_format",
    ]
    assert out.getvalue() == (
        "Chart withdrawn. It stays out of the answer until its next release.\n"
    )


@pytest.mark.django_db
def test_it_fails_when_no_release_has_the_chart() -> None:
    with pytest.raises(CommandError, match=r"^No release has that chart\.$"):
        call_command(COMMAND, CommunityChart.RATING_SPREAD.value)


def test_it_refuses_an_unknown_chart() -> None:
    with pytest.raises(CommandError, match="invalid choice"):
        call_command(COMMAND, "made_up_chart")
