"""The rules that make community stats safe to publish (#721, ADR 0153).

Each ``test_csNN_`` test is named for the rule it checks, and
``test_every_rule_has_a_test`` finds a rule with none. Made-up counts only.
"""

import ast
import re
from collections.abc import Callable
from dataclasses import fields, is_dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any

import pytest
from django.conf import settings

from apps.insights import disclosure
from apps.insights.disclosure import (
    US_STATES,
    AgePlayer,
    BandGroup,
    CommunityChart,
    CountGroup,
    Disclosure,
    DivisionPlayer,
    EngineVersion,
    PeoplePercentage,
    PredictedMatches,
    PredictionGroup,
    Progress,
    PublishedChart,
    PublishedPredictions,
    RatingGroup,
    RoundedCount,
    SizeGroup,
    SizeRange,
    StatePlayer,
    WithheldChart,
    live_predictions,
    matches_by_format,
    matches_by_hour,
    matches_by_month,
    matches_by_weekday,
    people_percentage,
    players_by_state,
    rating_spread,
    ratings_by_age,
    ratings_by_division,
    upset_rate,
)

JANUARY = date(2026, 1, 1)
FEBRUARY = date(2026, 2, 1)
MARCH = date(2026, 3, 1)
UNDER_10 = RoundedCount(at_least=None, fewer_than=10)
VERSION = EngineVersion(engine_version="1.2.3", parameters_version="open-1")


def at_least(count: int) -> RoundedCount:
    return RoundedCount(at_least=count, fewer_than=None)


def published(result: Disclosure) -> PublishedChart:
    assert isinstance(result.chart, PublishedChart)
    assert result.chart.status == "published"
    return result.chart


def withheld(result: Disclosure) -> WithheldChart:
    assert isinstance(result.chart, WithheldChart)
    assert result.chart.status == "sparse"
    return result.chart


def names(result: Disclosure) -> list[str]:
    return [group.name for group in published(result).groups]


def one_month(count: int) -> Disclosure:
    return matches_by_month({JANUARY: count}, first=JANUARY, last=JANUARY)


# Match charts


@pytest.mark.parametrize(
    ("count", "shown"),
    [(10, 10), (19, 10), (20, 20), (37, 30), (99, 90), (100, 100), (1009, 1000)],
)
def test_cs13_a_count_is_rounded_down_to_the_nearest_10(count: int, shown: int) -> None:
    assert published(one_month(count)).groups == (
        CountGroup("2026-01", at_least(shown)),
    )


def test_cs10_a_group_of_matches_shows_a_count_from_10() -> None:
    chart = published(
        matches_by_month({JANUARY: 9, FEBRUARY: 10}, first=JANUARY, last=FEBRUARY)
    )

    assert chart.groups == (
        CountGroup("2026-01", UNDER_10),
        CountGroup("2026-02", at_least(10)),
    )


def test_cs20_a_small_or_empty_match_group_shows_as_fewer_than_10() -> None:
    chart = published(
        matches_by_month({JANUARY: 9, MARCH: 40}, first=JANUARY, last=MARCH)
    )

    assert chart.groups == (
        CountGroup("2026-01", UNDER_10),
        CountGroup("2026-02", UNDER_10),
        CountGroup("2026-03", at_least(40)),
    )


def test_cs20_a_match_chart_shows_with_one_large_group() -> None:
    assert published(matches_by_format({"doubles": 100})).groups == (
        CountGroup("singles", UNDER_10),
        CountGroup("doubles", at_least(100)),
    )


def test_cs20_an_empty_month_looks_like_one_with_9_matches() -> None:
    empty = matches_by_month({FEBRUARY: 30}, first=JANUARY, last=FEBRUARY)
    small = matches_by_month({JANUARY: 9, FEBRUARY: 30}, first=JANUARY, last=FEBRUARY)

    assert empty == small


@pytest.mark.parametrize(
    ("publish", "minimum"),
    [
        (one_month, 10),
        (lambda count: matches_by_weekday({0: count}), 100),
        (lambda count: matches_by_format({"singles": count}), 100),
        (lambda count: matches_by_hour({18: count}), 200),
    ],
    ids=["month", "weekday", "format", "hour"],
)
def test_cs11_a_match_chart_opens_at_its_minimum(
    publish: Callable[[int], Disclosure], minimum: int
) -> None:
    before = withheld(publish(minimum - 1))
    assert before.progress is not None
    assert before.progress.minimum == minimum
    published(publish(minimum))


@pytest.mark.parametrize(
    ("counts", "opens"), [({0: 50, 3: 49}, False), ({0: 50, 3: 50}, True)]
)
def test_cs11_the_minimum_is_over_every_group(
    counts: dict[int, int], opens: bool
) -> None:
    result = matches_by_weekday(counts)

    assert isinstance(result.chart, PublishedChart) is opens


@pytest.mark.parametrize(
    ("count", "so_far"),
    [
        (0, UNDER_10),
        (9, UNDER_10),
        (10, at_least(10)),
        (57, at_least(50)),
        (99, at_least(90)),
    ],
)
def test_cs17_a_withheld_match_chart_shows_rounded_progress(
    count: int, so_far: RoundedCount
) -> None:
    assert withheld(matches_by_weekday({2: count})) == WithheldChart(
        chart=CommunityChart.MATCHES_BY_WEEKDAY,
        rating_format=None,
        demonstration=False,
        progress=Progress(so_far=so_far, minimum=100),
    )


def test_cs17_a_withheld_match_chart_never_says_where_its_matches_are() -> None:
    assert matches_by_weekday({0: 57}) == matches_by_weekday({5: 30, 6: 22})


def test_cs06_a_match_chart_has_no_format_choice() -> None:
    for result in (
        one_month(10),
        matches_by_weekday({0: 100}),
        matches_by_format({"singles": 100}),
        matches_by_hour({0: 200}),
    ):
        assert published(result).rating_format is None


def test_cs04_matches_are_grouped_by_format_never_by_category() -> None:
    assert names(matches_by_format({"singles": 60, "doubles": 60})) == [
        "singles",
        "doubles",
    ]
    for category in ("mixed_doubles", "doubles_men", "doubles_women"):
        with pytest.raises(ValueError, match=disclosure.UNKNOWN_GROUP):
            matches_by_format({"doubles": 100, category: 100})


def test_cs25_a_chart_of_match_counts_is_not_a_demonstration() -> None:
    assert published(one_month(10)).demonstration is False
    assert withheld(one_month(9)).demonstration is False


def test_cs24_match_groups_come_from_fixed_lists_in_a_fixed_order() -> None:
    assert names(matches_by_weekday({6: 50, 0: 50})) == [
        "monday",
        "tuesday",
        "wednesday",
        "thursday",
        "friday",
        "saturday",
        "sunday",
    ]
    assert names(matches_by_hour({23: 200})) == [str(hour) for hour in range(24)]
    assert names(
        matches_by_month({MARCH: 10}, first=date(2025, 11, 1), last=MARCH)
    ) == ["2025-11", "2025-12", "2026-01", "2026-02", "2026-03"]


@pytest.mark.parametrize(
    "publish",
    [
        lambda: matches_by_weekday({7: 100}),
        lambda: matches_by_hour({24: 200}),
        lambda: matches_by_hour({-1: 200}),
        lambda: matches_by_month({MARCH: 10}, first=JANUARY, last=FEBRUARY),
        lambda: matches_by_month({date(2026, 1, 2): 10}, first=JANUARY, last=MARCH),
        lambda: matches_by_month(
            {datetime(2026, 1, 1): 10},
            first=JANUARY,
            last=MARCH,
        ),
    ],
)
def test_cs24_a_match_group_outside_the_fixed_list_is_refused(
    publish: Callable[[], Disclosure],
) -> None:
    with pytest.raises(ValueError, match=disclosure.UNKNOWN_GROUP):
        publish()


@pytest.mark.parametrize(
    ("first", "last"),
    [(MARCH, JANUARY), (date(2026, 1, 15), MARCH), (JANUARY, date(2026, 3, 31))],
)
def test_a_month_range_must_run_between_firsts_of_months(
    first: date, last: date
) -> None:
    with pytest.raises(ValueError, match=disclosure.BAD_MONTHS):
        matches_by_month({}, first=first, last=last)


def test_a_negative_count_is_refused() -> None:
    with pytest.raises(ValueError, match=disclosure.BAD_COUNT):
        matches_by_weekday({0: 200, 1: -1})


@pytest.mark.parametrize(
    ("lowest", "highest"), [(None, None), (10, 10), (37, None), (0, None), (None, 37)]
)
def test_cs13_a_rounded_count_can_only_hold_a_rounded_count(
    lowest: int | None, highest: int | None
) -> None:
    with pytest.raises(ValueError, match=disclosure.BAD_ROUNDED_COUNT):
        RoundedCount(at_least=lowest, fewer_than=highest)


# The rating spread


def spread(
    counts: dict[float, int],
    rating_format: str = "doubles",
    *,
    version: EngineVersion | None = VERSION,
) -> Disclosure:
    """A spread of ``counts`` players at each rating."""
    return rating_spread(
        [rating for rating, count in counts.items() for _ in range(count)],
        rating_format=rating_format,
        version=version,
    )


def band(rating_from: float, rating_to: float, count: int) -> BandGroup:
    return BandGroup(
        name=f"{rating_from:.1f} to {rating_to:.1f}",
        rating_from=rating_from,
        rating_to=rating_to,
        count=at_least(count),
    )


def test_cs11_a_rating_spread_opens_at_50_players() -> None:
    assert withheld(spread({2.0: 10, 3.0: 20, 4.0: 19})).progress == Progress(
        so_far=at_least(40), minimum=50
    )
    assert names(spread({2.0: 10, 3.0: 20, 4.0: 20})) == [
        "2.0 to 2.5",
        "2.5 to 3.5",
        "3.5 to 8.0",
    ]


def test_cs09_a_band_holds_its_lower_end_and_the_last_also_holds_8() -> None:
    edges = [2.0 + 0.5 * number for number in range(12)]
    chart = published(spread(dict.fromkeys(edges, 10) | {8.0: 10}))

    assert chart.groups == (
        *(band(edge, edge + 0.5, 10) for edge in edges[:-1]),
        band(7.5, 8.0, 20),
    )


def test_cs09_a_rating_just_under_an_edge_is_in_the_band_below() -> None:
    chart = published(spread({2.0: 30, 2.4999999999: 10, 2.5: 20, 3.0: 20}))

    assert chart.groups[0] == band(2.0, 2.5, 40)


@pytest.mark.parametrize(
    "rating", [1.9999, 8.0001, float("nan"), float("inf"), float("-inf")]
)
def test_cs09_a_rating_outside_the_bands_is_refused(rating: float) -> None:
    with pytest.raises(ValueError, match=disclosure.BAD_RATING):
        spread({3.0: 60, rating: 1})


def test_cs10_a_rating_band_needs_10_players() -> None:
    # 2.0 to 2.5 has 9 or 10, so it merges or stands alone.
    assert names(spread({2.0: 9, 2.5: 20, 3.0: 20, 3.5: 20}))[0] == "2.0 to 3.0"
    assert names(spread({2.0: 10, 2.5: 20, 3.0: 20, 3.5: 20}))[0] == "2.0 to 2.5"


def test_cs14_a_small_band_joins_the_next_ones_up_until_large_enough() -> None:
    result = spread({2.0: 4, 2.5: 4, 3.0: 2, 3.5: 30, 4.0: 30})

    assert published(result).groups == (
        band(2.0, 3.5, 10),
        band(3.5, 4.0, 30),
        band(4.0, 8.0, 30),
    )


def test_cs14_the_last_small_band_joins_the_group_below() -> None:
    result = spread({2.0: 20, 3.0: 20, 4.0: 20, 7.5: 9})

    assert published(result).groups[-1] == band(3.5, 8.0, 20)


def test_cs16_a_spread_needs_three_groups() -> None:
    assert withheld(spread({2.0: 30, 3.0: 30})).progress is None
    assert len(published(spread({2.0: 30, 3.0: 30, 4.0: 10})).groups) == 3


def test_cs17_progress_stops_once_the_minimum_is_met() -> None:
    assert withheld(spread({2.0: 49})).progress is not None
    assert withheld(spread({2.0: 50})).progress is None


def test_cs17_charts_sparse_for_different_reasons_are_equal() -> None:
    # One band only, and two bands.
    assert spread({2.0: 50}) == spread({3.0: 400, 6.0: 90})
    # The same rounded progress from different players.
    assert spread({2.0: 41}) == spread({3.0: 20, 5.0: 29})
    assert withheld(spread({})).progress == Progress(so_far=UNDER_10, minimum=50)


def test_cs19_the_spread_shows_rounded_counts_only() -> None:
    chart = published(spread({2.0: 10, 3.0: 45, 4.0: 45}))

    assert {type(group) for group in chart.groups} == {BandGroup}


def test_cs09_a_group_gives_its_ends_as_numbers_that_match_its_name() -> None:
    # The app marks "you are here" from the ends (CS24), so a merged group
    # gives the ends of the bands in it, and the outer ones reach 2.0 and 8.0.
    groups = published(spread({2.5: 20, 3.5: 9, 4.5: 20, 5.0: 20, 5.5: 3})).groups

    assert groups == (band(2.0, 3.0, 20), band(3.0, 5.0, 20), band(5.0, 8.0, 20))


@pytest.mark.parametrize("version", [VERSION, None])
@pytest.mark.parametrize(
    ("publish", "enough", "too_few"),
    [
        (
            lambda counts, version: spread(counts, version=version),
            {2.0: 20, 3.0: 20, 4.0: 20},
            {2.0: 20},
        ),
        (
            lambda counts, version: ages(counts, version=version),
            {"18 to 29": 25, "30 to 39": 25, "40 to 49": 25},
            {"18 to 29": 25},
        ),
        (
            lambda counts, version: divisions(counts, version=version),
            {"mens": 25, "womens": 25},
            {"mens": 25},
        ),
    ],
    ids=["spread", "age", "division"],
)
def test_cs22_a_chart_of_ratings_carries_the_version_of_its_ratings(
    publish: Callable[[Any, EngineVersion | None], Disclosure],
    enough: dict[Any, int],
    too_few: dict[Any, int],
    version: EngineVersion | None,
) -> None:
    assert published(publish(enough, version)).version == version
    assert withheld(publish(too_few, version)).version == version


@pytest.mark.parametrize(
    "publish",
    [
        lambda rating_format: spread({2.0: 60}, rating_format),
        lambda rating_format: ages({}, rating_format=rating_format),
        lambda rating_format: divisions({}, rating_format=rating_format),
        lambda rating_format: states({}, rating_format=rating_format),
    ],
    ids=["spread", "age", "division", "state"],
)
def test_cs06_a_player_chart_covers_official_ratings_only(
    publish: Callable[[str], Disclosure],
) -> None:
    for rating_format in ("singles", "doubles"):
        assert publish(rating_format).chart.rating_format == rating_format
    for category in ("mixed_doubles", "doubles_men", "doubles_women", ""):
        with pytest.raises(ValueError, match=disclosure.BAD_FORMAT):
            publish(category)


# Detail charts

RELEASE_YEAR = 2026
AGE_BANDS = (
    "18 to 29",
    "30 to 39",
    "40 to 49",
    "50 to 59",
    "60 to 69",
    "70 and over",
)
STARTING_AGES = dict(zip(AGE_BANDS, (18, 30, 40, 50, 60, 70), strict=True))


def born(age: int) -> int:
    """The birth year of a player who is ``age`` on January 1, by CS7."""
    return RELEASE_YEAR - age - 1


def age_players(
    band: str, count: int, *, rating: float = 3.0, shows_age: bool = True
) -> list[AgePlayer]:
    year = born(STARTING_AGES[band])
    return [AgePlayer(birth_year=year, rating=rating, shows_age=shows_age)] * count


def ages(
    counts: dict[str, int],
    *,
    previous: tuple[str, ...] = (),
    rating_format: str = "doubles",
    extra: tuple[AgePlayer, ...] = (),
    version: EngineVersion | None = VERSION,
) -> Disclosure:
    players = [p for band, count in counts.items() for p in age_players(band, count)]
    return ratings_by_age(
        [*players, *extra],
        rating_format=rating_format,
        release_year=RELEASE_YEAR,
        previous=previous,
        version=version,
    )


def division_players(
    division: str, count: int, *, rating: float = 3.0, shows: bool = True
) -> list[DivisionPlayer]:
    player = DivisionPlayer(
        division=division,
        rating=rating,
        shows_division=shows,
        adult_on_release_day=True,
    )
    return [player] * count


def divisions(
    counts: dict[str, int],
    *,
    previous: tuple[str, ...] = (),
    rating_format: str = "doubles",
    extra: tuple[DivisionPlayer, ...] = (),
    version: EngineVersion | None = VERSION,
) -> Disclosure:
    players = [
        p for name, count in counts.items() for p in division_players(name, count)
    ]
    return ratings_by_division(
        [*players, *extra],
        rating_format=rating_format,
        previous=previous,
        version=version,
    )


def state_player(
    state: str | None,
    *,
    region: bool = True,
    area: bool = True,
    adult: bool = True,
) -> StatePlayer:
    return StatePlayer(
        state=state,
        shows_region=region,
        shows_in_area_rankings=area,
        adult_on_release_day=adult,
    )


def states(
    counts: dict[str, int],
    *,
    previous: tuple[str, ...] = (),
    rating_format: str = "doubles",
    extra: tuple[StatePlayer, ...] = (),
) -> Disclosure:
    players = [
        state_player(name) for name, count in counts.items() for _ in range(count)
    ]
    return players_by_state(
        [*players, *extra], rating_format=rating_format, previous=previous
    )


EVEN_AGES = {"18 to 29": 25, "30 to 39": 25, "40 to 49": 25}
# Ohio is the smallest that shows, so CS15 hides it.
FOUR_STATES = {"Florida": 30, "Ohio": 25, "Texas": 30, "Utah": 30}


def test_cs02_a_player_who_hides_the_detail_is_not_counted() -> None:
    hidden_age = age_players("18 to 29", 1, shows_age=False)[0]
    short = EVEN_AGES | {"18 to 29": 24}
    assert ages(short, extra=(hidden_age,)) == ages(short)
    assert ages(short) != ages(EVEN_AGES)

    hidden_division = division_players("womens", 1, shows=False)[0]
    withheld(divisions({"mens": 25, "womens": 24}, extra=(hidden_division,)))
    published(divisions({"mens": 25, "womens": 25}))


@pytest.mark.parametrize(("region", "area"), [(False, True), (True, False)])
def test_cs02_a_state_needs_both_place_settings(region: bool, area: bool) -> None:
    short = FOUR_STATES | {"Ohio": 24}
    hidden = state_player("Ohio", region=region, area=area)

    assert states(short, extra=(hidden,)) == states(short)
    # One more who shows both makes a fourth state, and the chart opens.
    assert states(short, extra=(state_player("Ohio"),)) != states(short)


def test_cs03_nobody_under_18_is_counted_by_age() -> None:
    # 30 with other ratings: enough to change any band they would be put in,
    # the oldest included, and what is kept for the next release.
    def with_30_aged(age: int) -> Disclosure:
        player = AgePlayer(birth_year=born(age), rating=8.0, shows_age=True)
        return ages(EVEN_AGES, extra=(player,) * 30)

    without = ages(EVEN_AGES)
    published(without)
    for age in (0, 13, 17):
        assert with_30_aged(age).chart == without.chart
        assert with_30_aged(age).large_enough == without.large_enough
    assert with_30_aged(18).chart != without.chart
    assert with_30_aged(70).chart != without.chart
    assert with_30_aged(70).large_enough != without.large_enough


def test_cs03_nobody_under_18_is_counted_by_division() -> None:
    def with_30(*, adult: bool) -> Disclosure:
        player = DivisionPlayer(
            division="womens",
            rating=8.0,
            shows_division=True,
            adult_on_release_day=adult,
        )
        return divisions(counts, extra=(player,) * 30)

    # A chart that shows, and one that 30 more women would open.
    for counts in ({"mens": 25, "womens": 25}, {"mens": 25, "womens": 24}):
        without = divisions(counts)
        assert with_30(adult=False).chart == without.chart
        assert with_30(adult=False).large_enough == without.large_enough
        assert with_30(adult=True).chart != without.chart


def test_cs03_nobody_under_18_is_counted_by_state() -> None:
    def with_30(state: str, *, adult: bool) -> Disclosure:
        return states(FOUR_STATES, extra=(state_player(state, adult=adult),) * 30)

    without = states(FOUR_STATES)
    # Ohio is the state that CS15 hides, Texas shows, and Iowa is empty.
    for state in ("Ohio", "Texas", "Iowa"):
        assert with_30(state, adult=False).chart == without.chart
        assert with_30(state, adult=False).large_enough == without.large_enough
        assert with_30(state, adult=True).chart != without.chart


@pytest.mark.parametrize(
    ("age", "band"),
    [
        (18, "18 to 29"),
        (29, "18 to 29"),
        (30, "30 to 39"),
        (39, "30 to 39"),
        (40, "40 to 49"),
        (50, "50 to 59"),
        (60, "60 to 69"),
        (69, "60 to 69"),
        (70, "70 and over"),
        (101, "70 and over"),
    ],
)
def test_cs07_the_age_is_the_one_on_january_1(age: int, band: str) -> None:
    player = AgePlayer(birth_year=born(age), rating=8.0, shows_age=True)
    chart = published(ages(dict.fromkeys(AGE_BANDS, 25), extra=(player,) * 25))

    # The 25 extra players lift the upper quarter of their own band only.
    assert [g.name for g in chart.groups if quartiles(g)[2] == 8.0] == [band]


def quartiles(group: object) -> tuple[float, float, float]:
    assert isinstance(group, RatingGroup)
    return group.middle_low, group.median, group.middle_high


def test_cs08_the_division_chart_always_says_who_is_left_out() -> None:
    counts = {"mens": 25, "womens": 30}
    everyone = published(divisions(counts))
    some_hide = published(
        divisions(counts, extra=tuple(division_players("mens", 9, shows=False)))
    )

    assert everyone.note == disclosure.DIVISION_NOTE
    assert "left out" in disclosure.DIVISION_NOTE
    assert some_hide == everyone
    assert names(divisions(counts)) == ["mens", "womens"]


def test_cs08_a_region_that_is_no_state_is_left_out(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(0)
    extra = [state_player(name) for name in (None, "", "Ontario", "ohio") * 30]

    assert states(FOUR_STATES, extra=tuple(extra)) == states(FOUR_STATES)
    assert caplog.records == []


def test_cs08_the_states_are_the_50_and_the_district_of_columbia() -> None:
    assert len(US_STATES) == len(set(US_STATES)) == 51
    assert list(US_STATES) == sorted(US_STATES)
    assert "District of Columbia" in US_STATES
    assert "Puerto Rico" not in US_STATES
    assert {"District of Columbia"} < set(
        names(states({**FOUR_STATES, "District of Columbia": 30}))
    )


def test_cs08_a_state_shows_a_size_and_never_a_rating() -> None:
    chart = published(states(FOUR_STATES))

    assert {type(group) for group in chart.groups} == {SizeGroup}
    assert [field.name for field in fields(StatePlayer)] == [
        "state",
        "shows_region",
        "shows_in_area_rankings",
        "adult_on_release_day",
    ]


def test_cs10_a_detail_group_never_shows_under_20() -> None:
    known = ("mens", "womens")

    withheld(divisions({"mens": 19, "womens": 400}, previous=known))
    published(divisions({"mens": 20, "womens": 400}, previous=known))


@pytest.mark.parametrize(
    ("count", "before", "shows"),
    [(24, False, False), (25, False, True), (20, True, True), (19, True, False)],
)
def test_cs12_a_group_appears_at_25_and_stays_until_under_20(
    count: int, before: bool, shows: bool
) -> None:
    division = divisions(
        {"mens": count, "womens": 30}, previous=("mens",) if before else ()
    )
    assert isinstance(division.chart, PublishedChart) is shows

    state = states(
        FOUR_STATES | {"Iowa": count, "Ohio": 20 if before else 25},
        previous=("Iowa", "Ohio") if before else (),
    )
    assert ("Iowa" in state.large_enough) is shows

    age = ages(
        {"18 to 29": count, "30 to 39": 60, "40 to 49": 60, "50 to 59": 60},
        previous=("18 to 29",) if before else (),
    )
    assert names(age)[0] == ("18 to 29" if shows else "18 to 39")


def test_cs12_only_a_group_with_exactly_the_same_ends_keeps_its_place() -> None:
    counts = {"18 to 29": 10, "30 to 39": 12, "40 to 49": 60, "50 to 59": 60}
    rest = {"60 to 69": 60}

    # 22 players from 18 to 39.
    assert names(ages(counts | rest, previous=("18 to 39",)))[0] == "18 to 39"
    assert names(ages(counts | rest, previous=("18 to 29", "30 to 39")))[0] == (
        "18 to 49"
    )


def test_cs12_a_group_joined_from_above_is_tested_with_its_new_ends() -> None:
    # "60 to 69" stays at 21. With the last band it is a new group of 23, under
    # 25, so it joins the one below too.
    counts = {"18 to 29": 30, "30 to 39": 30, "40 to 49": 30, "50 to 59": 30}
    top = {"60 to 69": 21, "70 and over": 2}

    result = ages(counts | top, previous=("60 to 69",))
    assert names(result) == ["18 to 29", "30 to 39", "40 to 49", "50 and over"]
    # The last release had the joined group, so 23 is enough.
    kept = ages(counts | top, previous=("60 to 69", "60 and over"))
    assert names(kept)[-1] == "60 and over"


def test_cs12_the_large_enough_names_include_hidden_and_withheld_groups() -> None:
    hidden = states(FOUR_STATES)
    assert "Ohio" not in names(hidden)
    assert hidden.large_enough == ("Florida", "Ohio", "Texas", "Utah")

    sparse = divisions({"mens": 24, "womens": 25})
    withheld(sparse)
    assert sparse.large_enough == ("womens",)

    one_band = ages({"18 to 29": 30})
    withheld(one_band)
    assert one_band.large_enough == ("18 and over",)
    assert ages({"18 to 29": 24}).large_enough == ()


def test_cs12_the_next_release_uses_the_names_of_the_last() -> None:
    first = divisions({"mens": 25, "womens": 24})
    withheld(first)

    # Men's stays at 20 because the withheld release had it.
    published(divisions({"mens": 20, "womens": 25}, previous=first.large_enough))


def test_cs12_charts_with_no_gap_keep_no_names() -> None:
    assert spread({2.0: 30, 3.0: 30, 4.0: 30}).large_enough == ()
    assert one_month(50).large_enough == ()


@pytest.mark.parametrize(
    ("count", "size"),
    [
        (25, "20 to 49"),
        (49, "20 to 49"),
        (50, "50 to 99"),
        (99, "50 to 99"),
        (100, "100 to 249"),
        (249, "100 to 249"),
        (250, "250 to 499"),
        (499, "250 to 499"),
        (500, "500 to 999"),
        (999, "500 to 999"),
        (1000, "1,000 or more"),
        (5000, "1,000 or more"),
    ],
)
def test_cs13_a_detail_group_shows_a_size_range(count: int, size: str) -> None:
    group = published(divisions({"mens": count, "womens": 25})).groups[0]

    assert isinstance(group, RatingGroup)
    assert group.size == size


def with_ratings(ratings: list[float]) -> RatingGroup:
    """The men's group of a chart where the men have ``ratings``."""
    men = [division_players("mens", 1, rating=rating)[0] for rating in ratings]
    group = published(divisions({"womens": 25}, extra=tuple(men))).groups[0]
    assert isinstance(group, RatingGroup)
    return group


def test_cs13_the_statistics_of_25_are_the_7th_13th_and_19th_ratings() -> None:
    ratings = [2.0 + 0.1 * position for position in range(1, 26)]

    assert with_ratings(ratings[::-1]) == RatingGroup(
        name="mens",
        size=SizeRange.FROM_20,
        median=3.3,
        middle_low=2.7,
        middle_high=3.9,
    )


def test_cs13_a_statistic_is_a_stored_rating_never_an_average() -> None:
    # An average of the 13th and 14th of 26 would be 5.0.
    assert with_ratings([2.0] * 13 + [8.0] * 13).median == 2.0


@pytest.mark.parametrize(
    ("rating", "shown"),
    [(3.25, 3.3), (3.35, 3.4), (3.45, 3.5), (3.2499999, 3.2), (2.05, 2.1), (8.0, 8.0)],
)
def test_cs13_a_statistic_is_rounded_to_a_tenth_with_a_half_up(
    rating: float, shown: float
) -> None:
    assert with_ratings([rating] * 25).median == shown


def test_cs14_age_bands_merge_from_the_lowest() -> None:
    result = ages({"18 to 29": 10, "30 to 39": 20, "40 to 49": 25, "60 to 69": 40})

    assert names(result) == ["18 to 39", "40 to 49", "50 and over"]
    assert [group.size for group in published(result).groups] == ["20 to 49"] * 3  # type: ignore[union-attr]


def test_cs14_no_other_kind_of_group_merges() -> None:
    withheld(divisions({"mens": 24, "womens": 24}))
    assert "Ohio" not in states(FOUR_STATES | {"Ohio": 24, "Iowa": 24}).large_enough


def test_cs15_the_smallest_state_that_would_show_is_hidden_too() -> None:
    assert names(states(FOUR_STATES)) == ["Florida", "Texas", "Utah"]


def test_cs15_a_tie_hides_the_first_in_alphabetical_order() -> None:
    assert names(states(dict.fromkeys(("Utah", "Texas", "Ohio", "Iowa"), 30))) == [
        "Ohio",
        "Texas",
        "Utah",
    ]


def test_cs15_nothing_more_is_hidden_when_every_state_shows() -> None:
    everywhere = dict.fromkeys(US_STATES, 25)

    assert names(states(everywhere)) == list(US_STATES)
    # One state too small: it and the first of the others are hidden.
    assert names(states(everywhere | {"Wyoming": 24})) == list(US_STATES[1:-1])


def test_cs15_an_empty_state_looks_like_one_with_19() -> None:
    known = ("Iowa",)

    assert states(FOUR_STATES, previous=known) == states(
        FOUR_STATES | {"Iowa": 19}, previous=known
    )


def test_cs16_a_state_chart_needs_three_states_left() -> None:
    withheld(states({"Florida": 30, "Ohio": 30, "Texas": 30}))
    assert len(published(states(FOUR_STATES)).groups) == 3


def test_cs16_an_age_chart_needs_three_groups() -> None:
    withheld(ages({"18 to 29": 90, "30 to 39": 90}))
    assert len(published(ages(EVEN_AGES)).groups) == 3


def test_cs16_the_division_chart_shows_both_or_neither() -> None:
    assert names(divisions({"mens": 25, "womens": 25})) == ["mens", "womens"]
    withheld(divisions({"mens": 24, "womens": 900}))
    withheld(divisions({"mens": 900, "womens": 24}))


def test_cs17_a_detail_chart_never_shows_progress() -> None:
    for result in (ages({}), ages({"18 to 29": 30}), divisions({}), states({})):
        assert withheld(result).progress is None
    assert ages({}).chart == ages({"18 to 29": 24, "70 and over": 900}).chart
    assert states({}).chart == states({"Ohio": 900, "Utah": 24}).chart
    assert divisions({}).chart == divisions({"mens": 24, "womens": 900}).chart


def test_cs18_a_player_chart_never_says_that_a_group_is_missing() -> None:
    assert [field.name for field in fields(PublishedChart)] == [
        "chart",
        "rating_format",
        "demonstration",
        "groups",
        "note",
        "version",
        "status",
    ]
    for result in (
        spread({2.0: 30, 3.0: 30, 4.0: 30}),
        ages(EVEN_AGES),
        states(FOUR_STATES),
    ):
        assert published(result).note is None


def test_cs21_a_withdrawn_release_starts_its_groups_again_at_25() -> None:
    counts = {"mens": 22, "womens": 30}

    published(divisions(counts, previous=("mens", "womens")))
    withheld(divisions(counts, previous=()))


def test_cs24_player_groups_come_from_fixed_lists_in_a_fixed_order() -> None:
    backwards = dict.fromkeys(reversed(AGE_BANDS), 25)
    assert names(ages(backwards)) == list(AGE_BANDS)
    # A division outside the two is left out, an empty one included.
    extra = (*division_players("", 40), *division_players("mixed", 40))
    assert divisions({"womens": 25, "mens": 25}, extra=extra) == divisions(
        {"mens": 25, "womens": 25}
    )


def test_cs25_a_chart_of_ratings_is_a_demonstration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rating_charts: tuple[Callable[[], Disclosure], ...] = (
        lambda: spread({}),
        lambda: spread({2.0: 30, 3.0: 30, 4.0: 30}),
        lambda: ages(EVEN_AGES),
        lambda: divisions({"mens": 25, "womens": 25}),
    )
    assert all(publish().chart.demonstration for publish in rating_charts)
    # The state chart counts players and shows no rating.
    assert states(FOUR_STATES).chart.demonstration is False

    monkeypatch.setattr(disclosure, "DEMONSTRATION_RATINGS", False)
    assert not any(publish().chart.demonstration for publish in rating_charts)


@pytest.mark.parametrize(
    "make",
    [
        lambda flag: AgePlayer(birth_year=1990, rating=3.0, shows_age=flag),
        lambda flag: DivisionPlayer(
            division="mens",
            rating=3.0,
            shows_division=flag,
            adult_on_release_day=True,
        ),
        lambda flag: state_player("Ohio", region=flag),
        lambda flag: state_player("Ohio", area=flag),
        lambda flag: state_player("Ohio", adult=flag),
    ],
)
def test_cs02_a_setting_passed_as_its_level_is_refused(
    make: Callable[[object], object],
) -> None:
    # "private" is truthy, so it would count a player who hides the detail.
    with pytest.raises(ValueError, match=disclosure.BAD_FLAG):
        make("private")


# Predictions


def predicted(
    chance_from: int,
    matches: int,
    hits: int = 0,
    *,
    mean: float | None = 0.05,
    version: EngineVersion | None = VERSION,
) -> PredictedMatches:
    """``mean`` is dropped for a group with no match, which has none."""
    return PredictedMatches(
        chance_from=chance_from,
        chance_to=chance_from + 10,
        matches=matches,
        hits=hits,
        mean_chance=mean if matches else None,
        version=version,
    )


PREDICTION_CHARTS = pytest.mark.parametrize(
    "publish", [upset_rate, live_predictions], ids=["upsets", "live"]
)
Predictions = Callable[[list[PredictedMatches]], Disclosure]


@PREDICTION_CHARTS
def test_cs11_a_prediction_chart_opens_at_200_matches(publish: Predictions) -> None:
    before = withheld(publish([predicted(0, 100), predicted(10, 99)]))
    assert before.progress == Progress(so_far=at_least(190), minimum=200)
    published(publish([predicted(0, 100), predicted(10, 100)]))


@PREDICTION_CHARTS
def test_cs11_two_versions_are_never_mixed(publish: Predictions) -> None:
    other = EngineVersion(engine_version="1.2.3", parameters_version="open-2")

    with pytest.raises(ValueError, match=disclosure.MIXED_VERSIONS):
        publish([predicted(0, 200), predicted(10, 200, version=other)])
    chart = published(publish([predicted(0, 200, version=other)]))
    assert chart.version == other


@PREDICTION_CHARTS
def test_cs10_a_group_of_predictions_needs_20_matches(publish: Predictions) -> None:
    chart = published(
        publish(
            [
                predicted(0, 200, 90, mean=0.07),
                predicted(10, 19, 19, mean=0.12),
                predicted(20, 20, 5, mean=0.25),
            ]
        )
    )

    assert chart.groups[:3] == (
        PredictionGroup("0 to 10", at_least(200), 45, 7),
        PredictionGroup(
            "10 to 20", RoundedCount(at_least=None, fewer_than=20), None, None
        ),
        PredictionGroup("20 to 30", at_least(20), 25, 25),
    )


@PREDICTION_CHARTS
def test_cs20_an_empty_prediction_group_looks_like_one_with_19(
    publish: Predictions,
) -> None:
    full = predicted(0, 200, 90)

    assert publish([full, predicted(10, 0)]) == publish([full, predicted(10, 19, 7)])


@pytest.mark.parametrize(
    ("hits", "percentage"), [(0, 0), (1, 1), (45, 23), (67, 34), (199, 100), (200, 100)]
)
def test_cs13_a_match_percentage_is_whole_with_a_half_up(
    hits: int, percentage: int
) -> None:
    # 0.5, 22.5, 33.5, and 99.5 percent round up. CS19 is about people, so
    # nothing stops at 5 or 95 here.
    group = published(upset_rate([predicted(0, 200, hits)])).groups[0]

    assert isinstance(group, PredictionGroup)
    assert group.percentage == percentage


@PREDICTION_CHARTS
def test_cs25_a_prediction_chart_is_a_demonstration(publish: Predictions) -> None:
    assert publish([predicted(0, 200)]).chart.demonstration is True
    assert withheld(publish([predicted(0, 0)])).demonstration is True
    assert publish([predicted(0, 200)]).large_enough == ()


@pytest.mark.parametrize(
    ("publish", "end"), [(upset_rate, 50), (live_predictions, 100)]
)
def test_cs24_prediction_groups_come_from_a_fixed_list(
    publish: Predictions, end: int
) -> None:
    every = [predicted(chance, 40) for chance in range(0, end, 10)]
    assert names(publish(every[::-1])) == [
        f"{chance} to {chance + 10}" for chance in range(0, end, 10)
    ]

    for chance_from, chance_to in ((0, 15), (5, 15), (10, 0), (100, 110)):
        odd = PredictedMatches(
            chance_from=chance_from,
            chance_to=chance_to,
            matches=200,
            hits=0,
            mean_chance=0.05,
            version=VERSION,
        )
        with pytest.raises(ValueError, match=disclosure.UNKNOWN_GROUP):
            publish([odd])


@PREDICTION_CHARTS
def test_a_prediction_chart_refuses_bad_groups(publish: Predictions) -> None:
    with pytest.raises(ValueError, match=disclosure.DUPLICATE_GROUP):
        publish([predicted(0, 200), predicted(0, 200)])
    with pytest.raises(ValueError, match=disclosure.NO_GROUPS):
        publish([])
    for matches, hits in ((200, 201), (200, -1), (-1, 0)):
        with pytest.raises(ValueError, match=disclosure.BAD_COUNT):
            publish([predicted(0, matches, hits)])


@pytest.mark.parametrize(
    ("mean", "shown"),
    [
        (0.0, 0),
        (0.0000123, 0),
        (0.004999, 0),
        # As written, not as the nearest binary float: 0.145 is just under a
        # half as one, and 0.285 * 100 is 28.499999999999996.
        (0.005, 1),
        (0.145, 15),
        (0.285, 29),
        (0.9949, 99),
        (1.0, 100),
        # The engine's mean can be float noise past the edge of its group.
        (0.10000000000000002, 10),
    ],
)
@PREDICTION_CHARTS
def test_cs13_a_mean_chance_is_a_whole_percent_with_a_half_up(
    publish: Predictions, mean: float, shown: int
) -> None:
    group = published(publish([predicted(0, 200, 90, mean=mean)])).groups[0]

    assert isinstance(group, PredictionGroup)
    assert group.mean_chance == shown


@pytest.mark.parametrize(
    "mean", [None, float("nan"), float("inf"), -0.01, 1.01, 45, True, "0.4"]
)
@PREDICTION_CHARTS
def test_a_prediction_chart_refuses_a_mean_that_is_no_chance(
    publish: Predictions, mean: Any
) -> None:
    # A small group is refused too, though it would show no mean.
    for matches in (200, 1):
        with pytest.raises(ValueError, match=disclosure.BAD_MEAN):
            publish([predicted(0, matches, mean=mean)])


@PREDICTION_CHARTS
def test_a_prediction_chart_refuses_a_mean_of_no_matches(publish: Predictions) -> None:
    empty = PredictedMatches(
        chance_from=0,
        chance_to=10,
        matches=0,
        hits=0,
        mean_chance=0.05,
        version=VERSION,
    )

    with pytest.raises(ValueError, match=disclosure.BAD_MEAN):
        publish([empty])


@pytest.mark.parametrize(
    ("sizes", "at_least_in_all"),
    [
        # Only 190 shows, and the chart shows only from 200.
        ((199, 19), 200),
        ((190, 19, 19), 200),
        ((200,), 200),
        ((209,), 200),
        ((209, 209), 400),
        ((209, 19, 39), 230),
        # A chart of 245 whose groups show 200.
        ((49, 49, 49, 49, 49), 200),
    ],
)
@PREDICTION_CHARTS
def test_cs18_the_matches_of_a_prediction_chart_follow_from_what_it_shows(
    publish: Predictions, sizes: tuple[int, ...], at_least_in_all: int
) -> None:
    """The number adds nothing to the groups, so it tells nothing of a hidden
    one, and it is never more than the true number."""
    chart = published(
        publish([predicted(10 * number, size) for number, size in enumerate(sizes)])
    )

    assert isinstance(chart, PublishedPredictions)
    assert chart.matches == at_least(at_least_in_all)
    assert at_least_in_all <= sum(sizes)


@PREDICTION_CHARTS
def test_cs20_nothing_tells_an_empty_prediction_group_from_one_with_19(
    publish: Predictions,
) -> None:
    full = predicted(0, 209, 90)

    assert publish([full]) == publish([full, predicted(10, 19, 7, mean=0.19)])


@PREDICTION_CHARTS
def test_cs17_a_prediction_chart_with_no_replay_yet_has_no_version(
    publish: Predictions,
) -> None:
    chart = withheld(publish([predicted(0, 0, version=None)]))

    assert chart.version is None
    assert chart.progress == Progress(
        so_far=RoundedCount(at_least=None, fewer_than=10), minimum=200
    )


# Percentages about people


@pytest.mark.parametrize(
    ("size", "was", "shows"),
    [(24, False, False), (25, False, True), (19, True, False), (20, True, True)],
)
def test_cs12_a_percentage_about_people_uses_the_25_and_20_limits(
    size: int, was: bool, shows: bool
) -> None:
    result = people_percentage(size // 2, size, was_large_enough=was)

    assert (result is not None) is shows


@pytest.mark.parametrize(
    ("part", "size", "percent", "bound"),
    [
        (0, 40, 10, "under"),
        (3, 40, 10, "under"),
        (4, 40, 10, "exact"),
        (36, 40, 90, "exact"),
        (37, 40, 90, "over"),
        (40, 40, 90, "over"),
        (0, 41, 5, "under"),
        (1, 41, 5, "under"),
        (2, 41, 5, "exact"),
        (39, 41, 95, "exact"),
        (40, 41, 95, "over"),
        (41, 41, 95, "over"),
        # 9.5 and 94.5 percent are rounded before the cap (CS13).
        (19, 200, 10, "exact"),
        (189, 200, 95, "exact"),
    ],
)
def test_cs19_a_percentage_about_people_stops_at_its_limits(
    part: int, size: int, percent: int, bound: str
) -> None:
    result = people_percentage(part, size, was_large_enough=False)

    assert result == PeoplePercentage(percent=percent, bound=bound)  # type: ignore[arg-type]


def test_a_percentage_about_people_refuses_an_impossible_part() -> None:
    for part, size in ((31, 30), (-1, 30), (0, -1)):
        with pytest.raises(ValueError, match=disclosure.BAD_COUNT):
            people_percentage(part, size, was_large_enough=False)


# CS22: one way out

SOURCE = Path(disclosure.__file__)
# Each one is a fixed list or a flag. None reads a row.
ALLOWED_APP_NAMES = {
    ("apps.matches.models", "MatchFormat"),
    ("apps.matches.models", "OfficialRatingFormat"),
    ("apps.players.models", "GenderDivision"),
    ("apps.ratings.schemas", "DEMONSTRATION_RATINGS"),
}
ALLOWED_MODULES = {
    "collections.abc",
    "dataclasses",
    "datetime",
    "decimal",
    "enum",
    "typing",
}
# Every value a caller passes in is one of these, and none may come back.
PRIVATE_NUMBERS = (23, 4447, 1961, 5.4321, 6.7891)


def test_cs22_the_module_cannot_log_or_read_a_row() -> None:
    tree = ast.parse(SOURCE.read_text())
    imported: set[tuple[str, str]] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported |= {(alias.name, "") for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0
            imported |= {(node.module or "", alias.name) for alias in node.names}
    from_apps = {name for name in imported if name[0].startswith("apps.")}

    assert from_apps <= ALLOWED_APP_NAMES
    assert {module for module, _ in imported - from_apps} <= ALLOWED_MODULES
    called = {
        node.func.id if isinstance(node.func, ast.Name) else node.func.attr
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name | ast.Attribute)
    }
    assert called.isdisjoint(
        {"print", "today", "now", "open", "__import__", "getLogger"}
    )
    assert not any(
        isinstance(node, ast.Attribute) and node.attr == "objects"
        for node in ast.walk(tree)
    )


def test_cs22_every_error_has_a_fixed_text() -> None:
    raised = [
        node.exc
        for node in ast.walk(ast.parse(SOURCE.read_text()))
        if isinstance(node, ast.Raise)
    ]

    assert raised
    for error in raised:
        assert isinstance(error, ast.Call)
        assert isinstance(error.func, ast.Name)
        assert error.func.id == "ValueError"
        assert [type(argument) for argument in error.args] == [ast.Name]
        assert isinstance(getattr(disclosure, error.args[0].id), str)  # type: ignore[attr-defined]


def test_cs22_an_input_does_not_show_its_values() -> None:
    inputs = (
        AgePlayer(birth_year=1961, rating=5.4321, shows_age=True),
        DivisionPlayer(
            division="womens",
            rating=5.4321,
            shows_division=True,
            adult_on_release_day=True,
        ),
        state_player("Ohio"),
        predicted(0, 4447, 23),
    )

    assert [repr(value) for value in inputs] == [
        "AgePlayer()",
        "DivisionPlayer()",
        "StatePlayer()",
        "PredictedMatches()",
    ]


def test_cs22_the_names_kept_for_the_next_release_are_not_in_a_repr() -> None:
    assert "Ohio" not in repr(states(FOUR_STATES))


def every_chart() -> list[Disclosure]:
    """Every chart published, from counts and ratings that are not round."""
    men = division_players("mens", 23, rating=5.4321)
    men += division_players("mens", 4, rating=6.7891)
    return [
        spread({2.0: 23, 3.0: 47, 5.4321: 61}),
        spread({5.4321: 23}),
        ages({"18 to 29": 27, "30 to 39": 53, "40 to 49": 111}),
        divisions({"womens": 27}, extra=tuple(men)),
        states({"Florida": 27, "Ohio": 53, "Texas": 111, "Utah": 1003}),
        one_month(4447),
        matches_by_weekday({0: 4447, 1: 23}),
        matches_by_weekday({0: 23}),
        matches_by_format({"singles": 4447}),
        matches_by_hour({0: 4447, 1: 23}),
        upset_rate([predicted(0, 4447, 23), predicted(10, 23, 7)]),
        live_predictions([predicted(0, 4447, 23), predicted(10, 23, 7)]),
    ]


def numbers_in(value: object) -> list[float]:
    """Every number anywhere in a chart, group names left out."""
    if is_dataclass(value):
        return [n for f in fields(value) for n in numbers_in(getattr(value, f.name))]
    if isinstance(value, tuple):
        return [n for item in value for n in numbers_in(item)]
    if isinstance(value, bool) or not isinstance(value, int | float):
        return []
    return [value]


def test_cs22_no_raw_count_or_stored_rating_is_in_a_chart(
    caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    caplog.set_level(0)
    for result in every_chart():
        for group in getattr(result.chart, "groups", ()):
            if isinstance(group, RatingGroup):
                assert numbers_in(group) == [round(n, 1) for n in numbers_in(group)]
            elif isinstance(group, PredictionGroup):
                assert group.percentage in (None, 1, 30)
                assert group.mean_chance in (None, 5)
        assert set(numbers_in(result.chart)).isdisjoint(PRIVATE_NUMBERS)

    assert caplog.records == []
    assert capsys.readouterr() == ("", "")


def test_cs22_a_release_can_store_the_version_of_these_methods() -> None:
    assert disclosure.METHODS_VERSION == "2"


def test_cs24_every_chart_has_a_fixed_name_and_fixed_groups() -> None:
    fixed = (
        set(US_STATES)
        | {"mens", "womens", "singles", "doubles"}
        | set(names(matches_by_weekday({0: 100})))
        | {str(hour) for hour in range(24)}
        | {"2026-01"}
        | {f"{chance} to {chance + 10}" for chance in range(0, 100, 10)}
        | {f"{low / 2} to {high / 2}" for low in range(4, 16) for high in range(5, 17)}
        | {
            f"{low} to {high}"
            for low in (18, 30, 40, 50, 60)
            for high in (29, 39, 49, 59, 69)
        }
        | {f"{low} and over" for low in (18, 30, 40, 50, 60, 70)}
    )
    results = every_chart()

    assert {result.chart.chart for result in results} == set(CommunityChart)
    for result in results:
        shown = [group.name for group in getattr(result.chart, "groups", ())]
        assert {*shown, *result.large_enough} <= fixed


def test_every_rule_has_a_test() -> None:
    record = next((settings.BASE_DIR / "docs/adr").glob("0153-*.md")).read_text()
    rules = {int(number) for number in re.findall(r"^\*\*CS(\d+)\.", record, re.M)}
    tested = {
        int(number)
        for path in Path(__file__).parent.glob("test_*.py")
        for number in re.findall(r"^def test_cs(\d\d)_", path.read_text(), re.M)
    }

    assert rules == set(range(1, 26))
    assert tested == rules
