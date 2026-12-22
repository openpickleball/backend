"""What the three match charts count (#722, ADR 0153). Made-up matches only.

Every rule about size and rounding lives in ``apps.insights.disclosure``,
which has its own tests. These check what goes into it.
"""

from datetime import date, timedelta

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from apps.insights.community import match_charts
from apps.insights.disclosure import (
    CommunityChart,
    CountGroup,
    Progress,
    PublishedChart,
    RoundedCount,
    WithheldChart,
)
from apps.insights.tests.community_data import matches
from apps.matches.models import FlagReason, MatchFlag, MatchFormat, MatchStatus
from apps.matches.tests.factories import raw_update

pytestmark = pytest.mark.django_db

# A Tuesday, the last day of its month.
TODAY = date(2026, 6, 30)
FEWER = RoundedCount(at_least=None, fewer_than=10)


def at_least(count: int) -> RoundedCount:
    return RoundedCount(at_least=count, fewer_than=None)


def charts(today: date = TODAY) -> dict[CommunityChart, PublishedChart | WithheldChart]:
    return {found.chart.chart: found.chart for found in match_charts(today)}


def groups(chart: CommunityChart, today: date = TODAY) -> dict[str, RoundedCount]:
    found = charts(today)[chart]
    assert isinstance(found, PublishedChart)
    counts = {}
    for group in found.groups:
        assert isinstance(group, CountGroup)
        counts[group.name] = group.count
    return counts


def test_there_are_three_charts_in_their_fixed_order() -> None:
    assert [found.chart.chart for found in match_charts(TODAY)] == [
        CommunityChart.MATCHES_BY_MONTH,
        CommunityChart.MATCHES_BY_WEEKDAY,
        CommunityChart.MATCHES_BY_FORMAT,
    ]
    for found in charts().values():
        assert found.demonstration is False
        assert found.rating_format is None


def test_cs11_months_open_at_10_matches_in_the_months_shown() -> None:
    matches(9, TODAY)
    matches(5, date(2025, 6, 30))
    withheld = charts()[CommunityChart.MATCHES_BY_MONTH]
    assert isinstance(withheld, WithheldChart)
    assert withheld.progress == Progress(so_far=FEWER, minimum=10)

    matches(1, date(2025, 7, 1))

    # Ten in all, in two months of fewer than 10 each.
    assert set(groups(CommunityChart.MATCHES_BY_MONTH).values()) == {FEWER}


def test_cs11_weekday_and_format_open_at_100_singles_and_doubles_together() -> None:
    matches(60, TODAY, format=MatchFormat.SINGLES)
    matches(39, TODAY)
    found = charts()
    for chart in (CommunityChart.MATCHES_BY_WEEKDAY, CommunityChart.MATCHES_BY_FORMAT):
        withheld = found[chart]
        assert isinstance(withheld, WithheldChart)
        assert withheld.progress == Progress(so_far=at_least(90), minimum=100)

    matches(1, TODAY)

    assert groups(CommunityChart.MATCHES_BY_FORMAT) == {
        "singles": at_least(60),
        "doubles": at_least(40),
    }
    assert groups(CommunityChart.MATCHES_BY_WEEKDAY)["tuesday"] == at_least(100)


def test_cs20_a_small_group_says_only_fewer_than_10() -> None:
    matches(91, TODAY)
    matches(9, TODAY - timedelta(days=1), format=MatchFormat.SINGLES)

    weekdays = groups(CommunityChart.MATCHES_BY_WEEKDAY)
    assert weekdays["tuesday"] == at_least(90)
    # Nine on a Monday look like none on a Sunday.
    assert weekdays["monday"] == weekdays["sunday"] == FEWER
    assert groups(CommunityChart.MATCHES_BY_FORMAT) == {
        "singles": FEWER,
        "doubles": at_least(90),
    }


def test_the_months_are_the_12_that_end_with_this_one() -> None:
    matches(10, date(2025, 7, 1))
    matches(10, date(2025, 12, 31))
    matches(10, date(2026, 1, 1))
    matches(20, TODAY)

    months = groups(CommunityChart.MATCHES_BY_MONTH)

    assert list(months) == [
        *(f"2025-{month:02}" for month in range(7, 13)),
        *(f"2026-{month:02}" for month in range(1, 7)),
    ]
    assert {name for name, count in months.items() if count != FEWER} == {
        "2025-07",
        "2025-12",
        "2026-01",
        "2026-06",
    }
    assert months["2026-06"] == at_least(20)


@pytest.mark.parametrize(
    ("today", "first", "last"),
    [
        (date(2026, 12, 31), "2026-01", "2026-12"),
        (date(2027, 1, 1), "2026-02", "2027-01"),
        (date(2028, 2, 29), "2027-03", "2028-02"),
    ],
)
def test_the_months_cross_a_year(today: date, first: str, last: str) -> None:
    matches(10, today)

    months = list(groups(CommunityChart.MATCHES_BY_MONTH, today))

    assert (len(months), months[0], months[-1]) == (12, first, last)


def test_a_match_outside_the_months_counts_only_by_weekday_and_format() -> None:
    """A match played in a time zone ahead can be dated next month."""
    matches(80, TODAY)
    # The first is a Wednesday, the second a Monday.
    matches(10, date(2026, 7, 1))
    matches(10, date(2025, 6, 30))

    months = groups(CommunityChart.MATCHES_BY_MONTH)
    assert "2026-07" not in months
    assert "2025-06" not in months
    assert [count for count in months.values() if count != FEWER] == [at_least(80)]
    weekdays = groups(CommunityChart.MATCHES_BY_WEEKDAY)
    assert weekdays["wednesday"] == weekdays["monday"] == at_least(10)
    assert groups(CommunityChart.MATCHES_BY_FORMAT)["doubles"] == at_least(100)


@pytest.mark.parametrize(
    "status", [MatchStatus.PENDING, MatchStatus.DISPUTED, MatchStatus.VOIDED]
)
def test_cs04_only_a_confirmed_match_counts(status: str) -> None:
    played = matches(10, TODAY)
    assert isinstance(charts()[CommunityChart.MATCHES_BY_MONTH], PublishedChart)

    raw_update(played[0], status=status)

    assert isinstance(charts()[CommunityChart.MATCHES_BY_MONTH], WithheldChart)


def test_cs04_a_match_held_as_a_possible_duplicate_does_not_count() -> None:
    played = matches(11, TODAY)
    MatchFlag.objects.create(
        match=played[0],
        reason=FlagReason.POSSIBLE_DUPLICATE,
        duplicate_of=played[1],
    )

    assert isinstance(charts()[CommunityChart.MATCHES_BY_MONTH], WithheldChart)


def test_the_three_charts_come_from_one_query() -> None:
    """So they cannot disagree about a match confirmed in between."""
    for day in range(1, 11):
        matches(1, date(2026, 6, day))

    with CaptureQueriesContext(connection) as captured:
        match_charts(TODAY)

    assert len(captured) == 1
