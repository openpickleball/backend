"""The group standing at /api/v1/me/insights/group-standing (#738, ADR 0168).

Where a signed-in Account's own Player stands in their age group and in
their division, worked out from the published monthly charts alone. Most
tests store a made-up chart to compare with. The last ones release the real
charts from made-up players. Made-up data only.
"""

import json
import logging
import math
from collections.abc import Callable, Iterator, Sequence
from dataclasses import asdict
from datetime import UTC, date, datetime
from typing import Any, Final

import pytest
from django.core.cache import cache
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext

from apps.accounts.tests.factories import UserFactory
from apps.insights.community import monthly_charts, release_charts, withdraw_chart
from apps.insights.disclosure import (
    CommunityChart,
    DivisionPlayer,
    EngineVersion,
    PublishedChart,
    RatingGroup,
    SizeRange,
    WithheldChart,
    ratings_by_division,
)
from apps.insights.group_standing import GROUP_STANDING_MINIMUM, group_standings
from apps.insights.models import CommunityRelease, ReleaseCadence
from apps.insights.tests.community_data import SHOWN, rate, rated
from apps.insights.tests.community_privacy import change, leave, set_privacy
from apps.matches.models import OfficialRatingFormat, RatingFormat
from apps.players.models import Player, Visibility
from apps.players.tests.factories import PlayerFactory
from apps.ratings.models import RatingState
from apps.ratings.tests.factories import MADE_UP_ENGINE_VERSION, MADE_UP_FINGERPRINT
from config.api import api

pytestmark = pytest.mark.django_db

PATH: Final = "/api/v1/me/insights/group-standing"
NOW: Final = datetime(2026, 6, 15, 12, 0, tzinfo=UTC)
RELEASED: Final = date(2026, 6, 1)
DETAILS: Final = ("age", "division")
HIDDEN: Final = Visibility.PRIVATE
VERSION: Final = EngineVersion(
    engine_version=MADE_UP_ENGINE_VERSION, parameters_version=MADE_UP_FINGERPRINT
)
SETTINGS: Final = {
    "age": "age_group_visibility",
    "division": "gender_division_visibility",
}


@pytest.fixture(autouse=True)
def _frozen_clock_and_clear_cache(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    # The throttles' counters live in the cache.
    cache.clear()
    monkeypatch.setattr("django.utils.timezone.now", lambda: NOW)
    yield
    cache.clear()


def born(age: int) -> int:
    """The birth year of a player who is ``age`` on January 1, 2026."""
    return RELEASED.year - age - 1


@pytest.fixture
def me() -> Player:
    """A woman, 55 on January 1, who counts in both doubles charts."""
    player: Player = PlayerFactory.create(
        birth_year=born(55), birth_month=6, gender_division="womens"
    )
    rate(player, 4.1)
    return player


def group(
    name: str,
    size: SizeRange = SizeRange.FROM_50,
    median: float = 3.4,
    middle_high: float = 3.9,
) -> RatingGroup:
    return RatingGroup(
        name=name, size=size, median=median, middle_low=3.0, middle_high=middle_high
    )


def published(
    chart: CommunityChart,
    groups: Sequence[RatingGroup],
    *,
    rating_format: str = "doubles",
    version: EngineVersion | None = VERSION,
) -> PublishedChart:
    return PublishedChart(
        chart=chart,
        rating_format=rating_format,
        demonstration=True,
        groups=tuple(groups),
        version=version,
    )


def sparse(chart: CommunityChart) -> WithheldChart:
    return WithheldChart(
        chart=chart,
        rating_format="doubles",
        demonstration=True,
        progress=None,
        version=VERSION,
    )


def store(
    *charts: PublishedChart | WithheldChart,
    released_on: date = RELEASED,
    cadence: str = ReleaseCadence.MONTHLY,
) -> None:
    CommunityRelease.objects.update_or_create(
        cadence=cadence,
        defaults={
            "released_on": released_on,
            "methods_version": "2",
            "charts": [asdict(chart) for chart in charts],
            "large_enough": {"ratings_by_age:doubles": ["secret band"]},
        },
    )


def store_both(
    size: SizeRange = SizeRange.FROM_50,
    *,
    median: float = 3.4,
    middle_high: float = 3.9,
    version: EngineVersion | None = VERSION,
    **values: Any,
) -> None:
    """Both doubles charts, with the same numbers for ``me``'s two groups."""
    numbers = {"median": median, "middle_high": middle_high}
    store(
        published(
            CommunityChart.RATINGS_BY_AGE,
            [
                group("18 to 29", SizeRange.FROM_1000, 7.0, 7.5),
                group("30 to 49", SizeRange.FROM_1000, 7.0, 7.5),
                group("50 and over", size, **numbers),
            ],
            version=version,
        ),
        published(
            CommunityChart.RATINGS_BY_DIVISION,
            [
                group("mens", SizeRange.FROM_1000, 7.0, 7.5),
                group("womens", size, **numbers),
            ],
            version=version,
        ),
        **values,
    )


def signed_in(account: Any) -> Client:
    client = Client()
    client.force_login(account)
    return client


def ask(player: Player, rating_format: str = "doubles") -> dict[str, Any]:
    response = signed_in(player.account).get(PATH, {"rating_format": rating_format})
    assert response.status_code == 200, response.content
    body: dict[str, Any] = response.json()
    return body


def reasons(player: Player) -> dict[str, str | None]:
    answer = ask(player)
    return {detail: answer[detail]["reason"] for detail in DETAILS}


def set_rating(player: Player, **values: Any) -> None:
    change(RatingState.objects.get(player=player, rating_format="doubles"), **values)


def without(reason: str) -> dict[str, str | None]:
    return {"standing": None, "group": None, "released_on": None, "reason": reason}


# The rule


def test_it_gives_both_standings_each_with_its_group_and_release(me: Player) -> None:
    store_both()

    shown = {"standing": "top_25", "released_on": "2026-06-01", "reason": None}
    assert ask(me) == {
        "rating_format": "doubles",
        "age": {**shown, "group": "50 and over"},
        "division": {**shown, "group": "womens"},
        "demonstration": True,
    }


@pytest.mark.parametrize(
    ("rating", "standing"),
    [
        (4.1, "top_25"),
        (3.95, "top_25"),
        (3.9499, "top_50"),
        (3.94, "top_50"),
        (3.45, "top_50"),
        (3.4499, "middle_or_below"),
        (3.42, "middle_or_below"),
        (2.0, "middle_or_below"),
    ],
)
def test_the_standing_follows_the_two_published_numbers(
    me: Player, rating: float, standing: str
) -> None:
    store_both(median=3.4, middle_high=3.9)
    set_rating(me, rating=rating)

    answer = ask(me)

    assert [answer[detail]["standing"] for detail in DETAILS] == [standing] * 2


def test_a_rating_exactly_on_a_line_counts_and_the_next_one_down_does_not(
    me: Player,
) -> None:
    """In floats, 60 sums of a tenth and 0.05 are not all what they read."""
    for tenths in range(20, 80):
        store_both(median=2.0, middle_high=tenths / 10)
        line = float(f"{tenths // 10}.{tenths % 10}5")
        for rating, on_top in ((line, True), (math.nextafter(line, 0), False)):
            set_rating(me, rating=rating)
            found = group_standings(me.account, OfficialRatingFormat.DOUBLES)
            assert (found.division.standing == "top_25") is on_top, rating


def test_singles_and_doubles_stand_apart(me: Player) -> None:
    rate(me, 3.0, RatingFormat.SINGLES)
    charts = [
        published(
            CommunityChart.RATINGS_BY_DIVISION,
            [group("mens"), group("womens", median=median, middle_high=median + 0.5)],
            rating_format=rating_format,
        )
        for rating_format, median in (("singles", 2.0), ("doubles", 5.0))
    ]
    store(*charts)

    assert ask(me, "singles")["division"]["standing"] == "top_25"
    assert ask(me, "singles")["rating_format"] == "singles"
    assert ask(me, "doubles")["division"]["standing"] == "middle_or_below"


# The groups


@pytest.mark.parametrize(
    ("age", "name"),
    [
        (18, "18 to 29"),
        (29, "18 to 29"),
        (30, "30 to 49"),
        (49, "30 to 49"),
        (50, "50 and over"),
        (93, "50 and over"),
    ],
)
@pytest.mark.parametrize("birth_month", [1, 12])
def test_the_age_group_is_the_band_that_holds_the_age_on_january_1(
    me: Player, age: int, name: str, birth_month: int
) -> None:
    store_both()
    change(me, birth_year=born(age), birth_month=birth_month)

    assert ask(me)["age"]["group"] == name


def test_the_year_is_the_releases_not_todays(me: Player) -> None:
    change(me, birth_year=born(49))
    store_both(released_on=date(2025, 12, 1))
    assert ask(me)["age"]["group"] == "30 to 49"
    change(me, birth_year=born(50))

    assert ask(me)["age"]["group"] == "30 to 49"


def test_an_age_between_the_bands_gets_no_other_band(me: Player) -> None:
    store(
        published(
            CommunityChart.RATINGS_BY_AGE,
            [group("18 to 29"), group("40 to 49"), group("60 and over")],
        )
    )

    # 55 on January 1.
    assert ask(me)["age"] == without("unavailable")


# When it does not show


def under_18(me: Player) -> None:
    change(me, birth_year=2010)


def not_in_rankings(me: Player) -> None:
    leave(me)


def detail_hidden(me: Player) -> None:
    set_privacy(me, age_group_visibility=HIDDEN, gender_division_visibility=HIDDEN)


def not_established(me: Player) -> None:
    set_rating(me, established=False)


def provisional(me: Player) -> None:
    set_rating(me, live_updates_since_recalculation=1)


def not_enough_players(_me: Player) -> None:
    [stored] = CommunityRelease.objects.values_list("charts", flat=True)
    for chart in stored:
        for shown in chart["groups"]:
            shown["size"] = SizeRange.FROM_20
    CommunityRelease.objects.update(charts=stored)


def unavailable(me: Player) -> None:
    set_rating(me, engine_version="another")


# In the order of the record: the first that fits is given.
PROBLEMS: Final[tuple[Callable[[Player], None], ...]] = (
    under_18,
    not_in_rankings,
    detail_hidden,
    not_established,
    provisional,
    not_enough_players,
    unavailable,
)


@pytest.mark.parametrize("problem", PROBLEMS)
def test_each_reason_alone(me: Player, problem: Callable[[Player], None]) -> None:
    store_both()
    problem(me)

    answer = ask(me)

    assert answer["age"] == answer["division"] == without(problem.__name__)


@pytest.mark.parametrize("first", range(len(PROBLEMS) - 1))
def test_the_first_reason_that_fits_is_given(me: Player, first: int) -> None:
    store_both()
    for problem in PROBLEMS[first:]:
        problem(me)
    assert set(reasons(me).values()) == {PROBLEMS[first].__name__}


def test_18_since_january_1_is_too_young_for_the_age_group_only(me: Player) -> None:
    store_both()
    change(me, birth_year=2008, birth_month=2)

    answer = ask(me)

    assert answer["age"] == without("under_18")
    assert answer["division"]["standing"] == "top_25"


def test_with_no_release_the_age_goes_by_this_year(me: Player) -> None:
    change(me, birth_year=2008, birth_month=2)

    assert reasons(me) == {"age": "under_18", "division": "unavailable"}


def test_an_account_with_no_player_has_no_rating() -> None:
    store_both()

    answer = signed_in(UserFactory.create()).get(PATH, {"rating_format": "doubles"})

    assert answer.status_code == 200
    assert answer.json() == {
        "rating_format": "doubles",
        "age": without("not_established"),
        "division": without("not_established"),
        "demonstration": True,
    }


def test_a_player_with_no_rating_is_not_established(me: Player) -> None:
    store_both()

    assert ask(me, "singles")["division"] == without("not_established")


def test_a_rating_never_replayed_is_provisional(me: Player) -> None:
    store_both()
    set_rating(me, calculated_as_of=None)

    assert set(reasons(me).values()) == {"provisional"}


def test_a_player_with_no_privacy_row_is_private(me: Player) -> None:
    store_both()
    me.privacy.delete()

    assert set(reasons(me).values()) == {"not_in_rankings"}


def test_a_player_whose_birth_year_was_removed_has_no_standing(me: Player) -> None:
    store_both()
    change(me, birth_year=None, birth_month=None)

    assert set(reasons(me).values()) == {"unavailable"}


def test_a_removed_division_is_in_no_group(me: Player) -> None:
    store_both()
    change(me, gender_division="")

    assert reasons(me) == {"age": None, "division": "unavailable"}


@pytest.mark.parametrize("detail", DETAILS)
def test_hiding_one_detail_leaves_the_other(me: Player, detail: str) -> None:
    store_both()
    assert ask(me)[detail]["standing"] == "top_25"

    set_privacy(me, **{SETTINGS[detail]: HIDDEN})

    [other] = set(DETAILS) - {detail}
    assert reasons(me) == {detail: "detail_hidden", other: None}
    set_privacy(me, **{SETTINGS[detail]: SHOWN})
    assert reasons(me) == {"age": None, "division": None}


def test_leaving_rankings_ends_both_at_once(me: Player) -> None:
    store_both()
    assert reasons(me) == {"age": None, "division": None}

    leave(me)

    assert set(reasons(me).values()) == {"not_in_rankings"}


def test_another_players_rating_and_settings_change_nothing(me: Player) -> None:
    store_both()
    before = ask(me)
    assert reasons(me) == {"age": None, "division": None}
    other: Player = PlayerFactory.create(
        birth_year=born(56), birth_month=6, gender_division="womens"
    )

    rate(other, 7.9)
    assert ask(me) == before
    set_privacy(other, **dict.fromkeys(SETTINGS.values(), HIDDEN))
    leave(other)

    assert set(reasons(other).values()) == {"not_in_rankings"}
    assert ask(me) == before


def test_a_player_without_a_rating_gets_no_other_players_standing(me: Player) -> None:
    store_both()
    unrated: Player = PlayerFactory.create(
        birth_year=born(55), birth_month=6, gender_division="womens"
    )

    assert set(reasons(unrated).values()) == {"not_established"}
    assert reasons(me) == {"age": None, "division": None}


# The chart


def test_there_is_no_standing_without_a_release(me: Player) -> None:
    assert set(reasons(me).values()) == {"unavailable"}


def test_another_cadence_is_never_read(me: Player) -> None:
    store_both(cadence=ReleaseCadence.WEEKLY)

    assert set(reasons(me).values()) == {"unavailable"}


def test_a_sparse_chart_has_too_few_players(me: Player) -> None:
    store(
        sparse(CommunityChart.RATINGS_BY_AGE),
        sparse(CommunityChart.RATINGS_BY_DIVISION),
    )

    assert set(reasons(me).values()) == {"not_enough_players"}


def test_a_withdrawn_chart_takes_its_standing_with_it(me: Player) -> None:
    store_both()

    withdraw_chart(CommunityChart.RATINGS_BY_AGE)

    assert reasons(me) == {"age": "unavailable", "division": None}


@pytest.mark.parametrize("field", ["engine_version", "parameter_fingerprint"])
def test_a_rating_of_another_version_waits(me: Player, field: str) -> None:
    store_both()
    set_rating(me, **{field: "another"})

    assert set(reasons(me).values()) == {"unavailable"}


def test_a_chart_with_no_version_is_not_compared(me: Player) -> None:
    store_both(version=None)

    assert set(reasons(me).values()) == {"unavailable"}


@pytest.mark.parametrize("size", SizeRange)
def test_only_the_smallest_size_range_is_too_small(me: Player, size: SizeRange) -> None:
    store_both(size)

    expected = "not_enough_players" if size == SizeRange.FROM_20 else None
    assert set(reasons(me).values()) == {expected}


@pytest.mark.parametrize("count", [GROUP_STANDING_MINIMUM - 1, GROUP_STANDING_MINIMUM])
def test_the_size_range_says_whether_a_group_has_the_minimum(
    me: Player, count: int
) -> None:
    players = [
        DivisionPlayer(
            division=division,
            rating=3.0,
            shows_division=True,
            adult_on_release_day=True,
        )
        for division in ("mens", "womens")
        for _ in range(count)
    ]
    found = ratings_by_division(
        players, rating_format="doubles", previous=(), version=VERSION
    )
    assert isinstance(found.chart, PublishedChart)
    store(found.chart)

    division = ask(me)["division"]

    assert (division["standing"] is not None) is (count >= GROUP_STANDING_MINIMUM)


# What it reads


def community(me: Player) -> list[Player]:
    """52 women aged 55 with ``me``, 25 men aged 22, and 25 aged 35."""
    others = []
    for age, count, division in (
        (55, 51, "womens"),
        (22, 25, "mens"),
        (35, 25, "mens"),
    ):
        others += rated(
            count, 3.0, birth_year=born(age), birth_month=1, gender_division=division
        )
    release_charts(ReleaseCadence.MONTHLY, monthly_charts, today=RELEASED)
    return others


def test_a_real_release_gives_a_standing_in_its_own_merged_band(me: Player) -> None:
    community(me)

    answer = ask(me)

    # Nobody is 40 to 49, so that band merged with the next one, and the rest
    # at the top joined it.
    assert answer["age"]["group"] == "40 and over"
    assert answer["division"]["group"] == "womens"
    assert [answer[detail]["standing"] for detail in DETAILS] == ["top_25"] * 2


def test_nothing_about_the_others_moves_it_until_the_next_release(me: Player) -> None:
    others = community(me)
    before = ask(me)
    states = list(RatingState.objects.exclude(player=me))

    change(states, rating=7.5)
    assert ask(me) == before
    set_privacy(others, age_group_visibility=HIDDEN, gender_division_visibility=HIDDEN)
    assert ask(me) == before
    leave(others)
    assert ask(me) == before
    change([other.account for other in others], is_active=False)
    assert ask(me) == before

    # Now only one player counts.
    release_charts(ReleaseCadence.MONTHLY, monthly_charts, today=date(2026, 7, 1))
    assert set(reasons(me).values()) == {"not_enough_players"}


def test_it_only_reads_and_never_the_groups_that_were_hidden(me: Player) -> None:
    store_both()

    with CaptureQueriesContext(connection) as queries:
        found = group_standings(me.account, OfficialRatingFormat.DOUBLES)

    assert len(queries) == 3
    for query in queries:
        assert query["sql"].startswith("SELECT")
        assert "large_enough" not in query["sql"]
    assert "secret band" not in repr(found) + json.dumps(ask(me))


def test_it_logs_nothing(me: Player, caplog: pytest.LogCaptureFixture) -> None:
    store_both()

    with caplog.at_level(logging.DEBUG, logger="apps"):
        group_standings(me.account, OfficialRatingFormat.DOUBLES)

    assert caplog.records == []


# The request


@pytest.mark.parametrize(
    "params",
    [{}, *({"rating_format": name} for name in ("mixed_doubles", "doubles_men", "x"))],
)
def test_only_singles_or_doubles_may_be_asked_for(
    me: Player, params: dict[str, str]
) -> None:
    response = signed_in(me.account).get(PATH, params)

    assert response.status_code == 422
    assert [error["field"] for error in response.json()["errors"]] == [
        "query.rating_format"
    ]


def test_a_signed_out_request_gets_401() -> None:
    assert Client().get(PATH, {"rating_format": "doubles"}).status_code == 401


def test_clients_never_store_it(me: Player) -> None:
    response = signed_in(me.account).get(PATH, {"rating_format": "doubles"})

    assert "no-store" in response["Cache-Control"]


def test_no_parameter_names_a_player() -> None:
    operation = api.get_openapi_schema()["paths"][PATH]["get"]

    assert operation["operationId"] == "get_my_group_standing"
    assert [each["name"] for each in operation["parameters"]] == ["rating_format"]
