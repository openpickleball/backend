"""The ratings by age and by division in the monthly release (#733, ADR 0153).

The size rules have their own tests (``test_disclosure.py``), and
``test_community_privacy.py`` compares the charts of a larger community.
These check which players go into each chart, the exact groups it shows,
which groups the next release remembers, and what is stored and logged.
Made-up players only.
"""

import json
import logging
import re
from datetime import UTC, date, datetime
from typing import Any

import pytest
from django.db import connection, models
from django.test.utils import CaptureQueriesContext

from apps.insights.community import (
    monthly_charts,
    rating_details,
    release_charts,
    release_monthly_charts,
    withdraw_chart,
)
from apps.insights.disclosure import DIVISION_NOTE, MIXED_VERSIONS, CommunityChart
from apps.insights.models import CommunityRelease, ReleaseCadence
from apps.insights.tests.community_data import (
    SHOWN,
    made_up_chart,
    rate,
    rated,
    stored,
)
from apps.insights.tests.community_privacy import leave, set_privacy
from apps.matches.models import RatingFormat
from apps.players.models import Player, Visibility
from apps.players.services import update_privacy
from apps.players.tests.factories import PlayerFactory
from apps.ratings.models import RatingState
from apps.ratings.tests.factories import make_replay

pytestmark = pytest.mark.django_db

MONTHLY = ReleaseCadence.MONTHLY
JUNE = date(2026, 6, 1)
JULY = date(2026, 7, 1)
AUGUST = date(2026, 8, 1)
SINGLES = RatingFormat.SINGLES
DOUBLES = RatingFormat.DOUBLES
VERSION = {"engine_version": "9.9.9", "parameters_version": "0123456789abcdef"}
AGE = "ratings_by_age"
DIVISION = "ratings_by_division"


def release(today: date = JUNE) -> None:
    release_charts(MONTHLY, monthly_charts, today=today)


def born(age: int, year: int = JUNE.year) -> int:
    """The birth year of a player who is ``age`` on January 1 of ``year``."""
    return year - age - 1


def aged(
    count: int, age: int, rating: float = 3.0, fmt: str = DOUBLES, **player: Any
) -> list[Player]:
    return rated(
        count, rating, fmt, **{"birth_year": born(age), "birth_month": 1, **player}
    )


def divided(
    count: int, division: str, rating: float = 3.0, fmt: str = DOUBLES, **player: Any
) -> list[Player]:
    return rated(count, rating, fmt, gender_division=division, **player)


def chart(name: str, rating_format: str = DOUBLES) -> dict[str, Any]:
    [found] = [
        found
        for found in stored(MONTHLY).charts
        if (found["chart"], found["rating_format"]) == (name, rating_format)
    ]
    return dict(found)


def names(name: str, rating_format: str = DOUBLES) -> list[str]:
    """The groups a chart shows, and none when it is sparse."""
    return [group["name"] for group in chart(name, rating_format).get("groups", [])]


def bands(first: int = 25, fmt: str = DOUBLES) -> list[Player]:
    """``first`` men aged 22, whom it returns, and 25 women in each of two
    other age bands. With 25 men, both charts show."""
    for age in (35, 45):
        aged(25, age, fmt=fmt, gender_division="womens")
    return aged(first, 22, fmt=fmt, gender_division="mens")


def group(
    name: str, size: str, median: float, middle_low: float, middle_high: float
) -> dict[str, Any]:
    return {
        "name": name,
        "size": size,
        "median": median,
        "middle_low": middle_low,
        "middle_high": middle_high,
    }


# What the release holds


def test_cs13_the_release_holds_both_charts_in_both_formats() -> None:
    # In a group of 25, the 7th, 13th, and 19th ratings.
    for age, division, lowest in ((22, "mens", 2.0), (35, "womens", 3.0)):
        for step in range(25):
            aged(1, age, round(lowest + step / 10, 1), gender_division=division)
    aged(52, 71, 5.04, gender_division="mens")
    for age, division in ((25, "mens"), (45, "womens"), (55, "womens")):
        aged(25, age, 3.25, SINGLES, gender_division=division)

    release()

    assert [
        (each["chart"], each["rating_format"], each["status"], each["demonstration"])
        for each in stored(MONTHLY).charts
    ] == [
        (AGE, "singles", "published", True),
        (AGE, "doubles", "published", True),
        (DIVISION, "singles", "published", True),
        (DIVISION, "doubles", "published", True),
    ]
    small, large = "20 to 49", "50 to 99"
    assert chart(AGE)["groups"] == [
        group("18 to 29", small, 3.2, 2.6, 3.8),
        group("30 to 39", small, 4.2, 3.6, 4.8),
        group("40 and over", large, 5.0, 5.0, 5.0),
    ]
    assert chart(AGE, SINGLES)["groups"] == [
        group("18 to 29", small, 3.3, 3.3, 3.3),
        group("30 to 49", small, 3.3, 3.3, 3.3),
        group("50 and over", small, 3.3, 3.3, 3.3),
    ]
    # Of 77 men, the 20th, 39th, and 58th.
    assert chart(DIVISION)["groups"] == [
        group("mens", large, 5.0, 3.9, 5.0),
        group("womens", small, 4.2, 3.6, 4.8),
    ]
    assert chart(DIVISION, SINGLES)["groups"] == [
        group("mens", small, 3.3, 3.3, 3.3),
        group("womens", large, 3.3, 3.3, 3.3),
    ]
    assert chart(DIVISION)["note"] == DIVISION_NOTE
    assert chart(AGE)["note"] is None


def test_cs16_the_division_chart_never_says_which_group_was_too_small() -> None:
    sparse = []
    for short, other in (("mens", "womens"), ("womens", "mens")):
        CommunityRelease.objects.all().delete()
        models.QuerySet(RatingState).all().delete()
        divided(24, short)
        divided(40, other)
        release()
        sparse.append(chart(DIVISION))

    assert sparse[0] == sparse[1]
    assert sparse[0]["status"] == "sparse"
    assert sparse[0]["progress"] is None
    assert not {"groups", "note"} & set(sparse[0])


def test_the_monthly_release_is_dated_by_the_utc_day(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    late = datetime(2026, 6, 30, 23, 59, tzinfo=UTC)
    monkeypatch.setattr("apps.insights.community.timezone.now", lambda: late)

    release_monthly_charts()

    [row] = CommunityRelease.objects.all()
    assert (row.cadence, row.released_on) == (MONTHLY, date(2026, 6, 30))


# Age


def test_cs07_a_birthday_moves_nobody_until_the_next_year() -> None:
    # Aged 29 and 39 on January 1, 2026, with birthdays all year.
    for month in (1, 6, 7, 12):
        for age in (29, 39, 49):
            aged(7, age, 3.0 + age / 100, birth_month=month)

    def groups(day: date) -> list[Any]:
        found = rating_details(day)[1].chart
        assert (found.chart, found.rating_format) == (AGE, "doubles")
        return [(each.name, each.size) for each in getattr(found, "groups", ())]

    size = "20 to 49"
    before = [("18 to 29", size), ("30 to 39", size), ("40 and over", size)]
    for day in (date(2026, 1, 1), date(2026, 6, 15), date(2026, 12, 31)):
        assert groups(day) == before
    assert groups(date(2027, 1, 1)) == [
        ("18 to 39", size),
        ("40 to 49", size),
        ("50 and over", size),
    ]


def test_cs03_a_player_who_turned_18_this_year_is_only_in_the_division_chart() -> None:
    """By the end of the birth month (ADR 0009)."""
    bands(24)
    [young] = aged(1, 17, birth_month=6, gender_division="mens")
    set_privacy(
        young,
        ranking_visibility=SHOWN,
        age_group_visibility=SHOWN,
        gender_division_visibility=SHOWN,
    )

    release(date(2026, 6, 29))
    assert (names(AGE), names(DIVISION)) == ([], [])

    release(JULY)
    assert (names(AGE), names(DIVISION)) == ([], ["mens", "womens"])

    release(date(2027, 1, 1))
    assert names(AGE) == ["18 to 29", "30 to 39", "40 and over"]


# Who is counted


@pytest.mark.parametrize(
    ("setting", "left"),
    [
        ("age_group_visibility", {AGE}),
        ("gender_division_visibility", {DIVISION}),
        ("ranking_visibility", {AGE, DIVISION}),
        ("city_region_visibility", set()),
    ],
)
def test_cs02_hiding_a_detail_leaves_its_chart_at_the_next_release(
    setting: str, left: set[str]
) -> None:
    """One player fewer than 50 changes the size of a group."""
    [player, *_] = bands(50)
    release()
    before = stored(MONTHLY).charts
    assert [chart(name)["groups"][0]["size"] for name in (AGE, DIVISION)] == [
        "50 to 99",
        "50 to 99",
    ]

    update_privacy(
        player=player, actor=player.account, changes={setting: Visibility.PRIVATE}
    )

    release(date(2026, 6, 30))
    assert stored(MONTHLY).charts == before
    release(JULY)
    assert {
        name
        for name in (AGE, DIVISION)
        if chart(name)["groups"][0]["size"] != "50 to 99"
    } == left


# The groups of the last release


def test_cs12_a_group_of_22_stays_only_in_the_format_that_had_it() -> None:
    """In both directions, so neither format can lend the other its groups."""
    for had_it, new in ((SINGLES, DOUBLES), (DOUBLES, SINGLES)):
        CommunityRelease.objects.all().delete()
        models.QuerySet(RatingState).all().delete()
        men = bands(25, had_it)
        release()
        leave(men[:3])
        bands(22, new)

        release(JULY)

        assert names(AGE, had_it) == ["18 to 29", "30 to 39", "40 and over"]
        assert names(DIVISION, had_it) == ["mens", "womens"]
        assert (names(AGE, new), names(DIVISION, new)) == ([], [])


def test_cs12_a_group_that_fell_under_20_needs_25_again() -> None:
    men = bands()
    release()
    leave(men[:6])
    release(JULY)
    assert names(DIVISION) == []

    set_privacy(men[:3], ranking_visibility=SHOWN)
    release(AUGUST)

    assert (names(AGE), names(DIVISION)) == ([], [])


def test_cs21_a_withdrawn_chart_starts_again_at_25_and_no_other_does() -> None:
    men = bands()
    release()
    leave(men[:3])
    withdraw_chart(CommunityChart.RATINGS_BY_AGE)

    release(JULY)

    assert names(AGE) == []
    assert names(DIVISION) == ["mens", "womens"]


def test_cs12_only_a_monthly_release_is_the_last_one() -> None:
    release_charts(
        ReleaseCadence.WEEKLY,
        lambda today: [
            made_up_chart(
                CommunityChart.RATINGS_BY_DIVISION,
                rating_format="doubles",
                large_enough=("mens", "womens"),
            )
        ],
        today=JUNE,
    )
    bands(22)

    release()

    assert names(DIVISION) == []


# What is read, stored, and logged


def test_cs22_the_release_stores_the_versions_of_the_ratings() -> None:
    bands()

    release()

    found = {
        (each["chart"], each["rating_format"]): (each["status"], each["version"])
        for each in stored(MONTHLY).charts
    }
    assert found == {
        (name, rating_format): (status, VERSION)
        for name in (AGE, DIVISION)
        for rating_format, status in (("singles", "sparse"), ("doubles", "published"))
    }


def test_cs17_nobody_looks_like_a_few_with_the_versions_too() -> None:
    make_replay(engine_version="1.0.0", parameter_fingerprint="fedcba9876543210")
    make_replay()
    release()
    nobody = stored(MONTHLY).charts
    bands(24)

    release(JULY)

    assert [each["version"] for each in nobody] == [VERSION] * 4
    assert stored(MONTHLY).charts == nobody


@pytest.mark.parametrize("rating_format", [SINGLES, DOUBLES])
def test_cs22_two_versions_fail_the_run_and_leave_the_last_release(
    rating_format: str,
) -> None:
    rated(1, 3.0)
    release()
    before = stored(MONTHLY)
    rate(PlayerFactory.create(), 3.0, rating_format, engine_version="9.9.10")

    with pytest.raises(ValueError, match=MIXED_VERSIONS) as caught:
        release(JULY)

    assert str(caught.value) == MIXED_VERSIONS
    after = stored(MONTHLY)
    assert (after.released_on, after.charts) == (JUNE, before.charts)


def test_cs22_no_exact_count_birth_year_or_player_is_stored_or_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    players = [
        *aged(27, 22, 3.1234, gender_division="mens"),
        *aged(31, 35, 3.6789, gender_division="womens"),
        *aged(33, 45, 4.4321, gender_division="womens"),
    ]

    with caplog.at_level(logging.DEBUG):
        release()

    row = stored(MONTHLY)
    assert row.large_enough == {
        "ratings_by_age:doubles": ["18 to 29", "30 to 39", "40 and over"],
        "ratings_by_division:doubles": ["mens", "womens"],
    }
    kept = json.dumps([row.charts, row.large_enough])
    assert names(AGE) == ["18 to 29", "30 to 39", "40 and over"]
    private = {"27", "31", "33", "64", "91", "3.1234", "3.6789", "4.4321"}
    private |= {str(player.birth_year) for player in players}
    private |= {str(player.public_code) for player in players}
    private |= {str(player.first_name) for player in players}
    for value in private:
        assert not re.search(rf"\b{re.escape(value)}\b", kept), "a private value"
    assert [record.getMessage() for record in caplog.records] == [
        "Community charts released."
    ]


def _detail_queries() -> list[str]:
    with CaptureQueriesContext(connection) as captured:
        rating_details(JUNE)
    return [query["sql"] for query in captured if "ratings_ratingstate" in query["sql"]]


def test_cs22_one_query_reads_both_formats_and_names_no_player() -> None:
    """One read, so the four charts cannot disagree about a player."""
    rated(1, 3.0)
    [few] = _detail_queries()
    rated(12, 3.0)
    rated(12, 3.0, SINGLES)

    [sql] = _detail_queries()

    assert sql == few
    selected = [part.split(" FROM ")[0] for part in sql.split("SELECT ")[1:]]
    assert len(selected) == 2
    for columns in selected:
        named = {column.split('"."')[1].split('"')[0] for column in columns.split(", ")}
        assert named == {
            "rating_format",
            "rating",
            "params_version",
            "engine_version",
            "parameter_fingerprint",
            "birth_year",
            "birth_month",
            "gender_division",
            "age_group_visibility",
            "gender_division_visibility",
        }
