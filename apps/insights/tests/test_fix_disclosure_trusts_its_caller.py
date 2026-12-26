"""The disclosure module checks the shape of what a caller passes (#721).

It trusted it. So a group of predictions that was not passed told a viewer
that it was empty, a privacy level passed as a flag published a percentage,
and one name passed for a list of names lost CS12. Made-up counts only.
"""

from collections.abc import Callable
from datetime import date, datetime
from typing import Any

import pytest

from apps.insights import disclosure
from apps.insights.disclosure import (
    Disclosure,
    EngineVersion,
    PredictedMatches,
    PredictionGroup,
    PublishedChart,
    RoundedCount,
    live_predictions,
    matches_by_month,
    matches_by_weekday,
    people_percentage,
    players_by_state,
    ratings_by_age,
    ratings_by_division,
    upset_rate,
)

VERSION = EngineVersion(engine_version="1.2.3", parameters_version="open-1")
LOWER_HALF = [f"{chance} to {chance + 10}" for chance in range(0, 50, 10)]
UPPER_HALF = [f"{chance} to {chance + 10}" for chance in range(50, 100, 10)]
CHARTS = pytest.mark.parametrize(
    ("publish", "names"),
    [(upset_rate, LOWER_HALF), (live_predictions, LOWER_HALF + UPPER_HALF)],
    ids=["upsets", "live"],
)
Publish = Callable[[list[PredictedMatches]], Disclosure]


def predicted(
    chance_from: Any = 40, chance_to: Any = 50, *, matches: Any = 200, hits: Any = 80
) -> PredictedMatches:
    return PredictedMatches(
        chance_from=chance_from,
        chance_to=chance_to,
        matches=matches,
        hits=hits,
        # Only a group with a match has a mean.
        mean_chance=0.45 if matches else None,
        version=VERSION,
    )


# Every group of a prediction chart shows


@CHARTS
def test_cs20_a_prediction_group_that_is_not_passed_shows_as_small(
    publish: Publish, names: list[str]
) -> None:
    chart = publish([predicted()]).chart

    assert isinstance(chart, PublishedChart)
    small = RoundedCount(at_least=None, fewer_than=20)
    assert chart.groups == tuple(
        PredictionGroup(name, RoundedCount(at_least=200, fewer_than=None), 40, 45)
        if name == "40 to 50"
        else PredictionGroup(name, small, None, None)
        for name in names
    )


@CHARTS
def test_cs20_a_group_not_passed_looks_like_one_with_0_or_19(
    publish: Publish, names: list[str]
) -> None:
    missing = publish([predicted()])

    assert missing == publish([predicted(), predicted(0, 10, matches=0, hits=0)])
    assert missing == publish([predicted(), predicted(0, 10, matches=19, hits=7)])


@pytest.mark.parametrize("chance", range(50, 100, 10))
def test_cs24_the_upset_rate_has_no_group_above_50(chance: int) -> None:
    with pytest.raises(ValueError, match=disclosure.UNKNOWN_GROUP):
        upset_rate([predicted(), predicted(chance, chance + 10)])


@CHARTS
@pytest.mark.parametrize(
    ("chance_from", "chance_to"),
    [(40.0, 50.0), (40, 50.0), (False, 10), ("40", "50"), (None, 50)],
)
def test_cs24_a_chance_that_is_no_whole_number_is_refused(
    publish: Publish, names: list[str], chance_from: Any, chance_to: Any
) -> None:
    with pytest.raises(ValueError, match=disclosure.UNKNOWN_GROUP):
        publish([predicted(chance_from, chance_to)])


# Flags, names, counts, and months


@pytest.mark.parametrize("flag", ["private", "", 1, None])
def test_cs12_a_percentage_refuses_a_flag_that_is_not_true_or_false(flag: Any) -> None:
    with pytest.raises(ValueError, match=disclosure.BAD_FLAG):
        people_percentage(1, 22, was_large_enough=flag)


@pytest.mark.parametrize(
    "publish",
    [
        lambda previous: ratings_by_age(
            [],
            rating_format="doubles",
            release_year=2026,
            previous=previous,
            version=None,
        ),
        lambda previous: ratings_by_division(
            [], rating_format="doubles", previous=previous, version=None
        ),
        lambda previous: players_by_state(
            [], rating_format="doubles", previous=previous
        ),
    ],
    ids=["age", "division", "state"],
)
def test_cs12_one_name_is_not_a_list_of_names(
    publish: Callable[[Any], Disclosure],
) -> None:
    for text in ("18 and over", ""):
        with pytest.raises(ValueError, match="names of the last release") as error:
            publish(text)
        assert "18 and over" not in str(error.value)


@pytest.mark.parametrize(
    "publish",
    [
        lambda: matches_by_weekday({0: 200, 1: True}),
        lambda: people_percentage(True, 30, was_large_enough=False),
        lambda: live_predictions([predicted(hits=True)]),
        lambda: live_predictions([predicted(), predicted(0, 10, matches=False)]),
    ],
)
def test_a_flag_is_not_a_count(publish: Callable[[], object]) -> None:
    with pytest.raises(ValueError, match=disclosure.BAD_COUNT):
        publish()


def test_cs22_a_month_range_at_the_end_of_the_calendar_has_the_fixed_error() -> None:
    last = date(9999, 12, 1)

    with pytest.raises(ValueError, match=disclosure.BAD_MONTHS):
        matches_by_month({}, first=last, last=last)


def test_cs22_a_month_range_of_datetimes_has_the_fixed_error() -> None:
    first: date = datetime(2026, 1, 1)

    with pytest.raises(ValueError, match=disclosure.BAD_MONTHS):
        matches_by_month({}, first=first, last=date(2026, 3, 1))
