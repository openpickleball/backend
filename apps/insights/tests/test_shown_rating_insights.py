"""The insights and community charts send shown ratings (#863, ADR 0170).

The other team's rating and the best wins use the shown ratings. The rating
gap groups, and the chance to win, stay on the real ones. A community chart
and the group standing compared with it are both on the shown scale. The
expected values are the engine's own. Made-up data only.
"""

from collections.abc import Iterator
from dataclasses import asdict
from datetime import date
from typing import Any

import open_engine
import pytest
from django.core.cache import cache

from apps.insights.community import rating_details, rating_spreads
from apps.insights.disclosure import (
    BandGroup,
    CommunityChart,
    EngineVersion,
    PublishedChart,
    RatingGroup,
    SizeRange,
)
from apps.insights.group_standing import NoStanding, Standing, group_standings
from apps.insights.highlights import highlights
from apps.insights.match_map import match_map
from apps.insights.models import CommunityRelease, ReleaseCadence
from apps.insights.schemas import highlights_out, match_map_out
from apps.insights.tests.community_data import rate
from apps.matches.models import MatchFormat, OfficialRatingFormat, RatingFormat, Team
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory
from apps.ratings.models import MatchUpdate, RatingReplay
from apps.ratings.tests.builders import saved_match
from apps.ratings.tests.factories import make_replay

pytestmark = pytest.mark.django_db

DAY = date(2026, 6, 1)
DOUBLES = OfficialRatingFormat.DOUBLES
V1, V2 = (
    open_engine.Config.published(name).parameter_fingerprint() for name in ("v1", "v2")
)


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def me() -> Player:
    player: Player = PlayerFactory.create()
    return player


def shown(*ratings: float) -> float:
    """The mean of the engine's shown ratings."""
    return sum(open_engine.shown_rating(rating) for rating in ratings) / len(ratings)


def _won(
    me: Player, replay: RatingReplay, own: float, others: tuple[float, float]
) -> str:
    """A doubles win of ``me``, whose team is rated ``own`` each, against two
    players with the ratings ``others`` before it."""
    match, teams = saved_match(
        players={
            Team.A: [me, PlayerFactory.create()],
            Team.B: PlayerFactory.create_batch(2),
        },
        games=((11, 5), (11, 7)),
        played_on=DAY,
    )
    before = dict.fromkeys(teams[Team.A], own) | dict(
        zip(teams[Team.B], others, strict=True)
    )
    MatchUpdate(
        match=match,
        replay=replay,
        rating_format=RatingFormat.DOUBLES,
        expected_a=0.5,
        actual_a=0.6,
        win_probability_a=0.5,
        players={
            player.public_code: {
                "rating_before": rating,
                "rating_after": rating,
                "delta": 0.0,
                "reliability_after": 70.0,
            }
            for player, rating in before.items()
        },
    ).save()
    return str(match.public_code)


def test_the_other_teams_rating_is_the_mean_of_the_shown_ones(me: Player) -> None:
    replay = make_replay(params_version="v2")
    # The first pair has the higher real mean, 1.8 to 1.75, and the second the
    # higher shown one.
    even = _won(me, replay, 1.2, (1.8, 1.8))
    uneven = _won(me, replay, 1.2, (0.5, 3.0))
    low = _won(me, replay, 1.2, (0.4, 0.4))
    assert shown(0.5, 3.0) > shown(1.8, 1.8)

    found = highlights_out(highlights(me.account, MatchFormat.DOUBLES))
    wins = found.best_wins.matches
    assert [item.code for item in wins] == [uneven, even, low]
    assert [item.opponent_rating for item in wins] == pytest.approx(
        [shown(0.5, 3.0), shown(1.8, 1.8), shown(0.4, 0.4)]
    )


def test_the_rating_gap_stays_on_the_real_ratings(me: Player) -> None:
    replay = make_replay(params_version="v2")
    # Shown, the teams are 2.18 and 2.04, which would be "even" (under 0.25).
    # For real they are 0.8 apart, past the 0.7 step of "much_higher".
    _won(me, replay, 1.2, (2.0, 2.0))
    assert shown(2.0) - shown(1.2) < 0.25
    found = highlights(me.account, MatchFormat.DOUBLES)
    counts = {gap.name: gap.matches_count for gap in found.rating_gaps}
    assert counts["much_higher"] == 1


def test_the_match_map_sends_the_shown_rating(me: Player) -> None:
    replay = make_replay(params_version="v2")
    for _ in range(5):
        _won(me, replay, 1.2, (1.0, 1.4))
    found = match_map_out(match_map(me.account, MatchFormat.DOUBLES))
    assert [item.opponent_rating for item in found.matches] == pytest.approx(
        [shown(1.0, 1.4)] * 5
    )


def test_a_v1_update_sends_the_plain_mean(me: Player) -> None:
    replay = make_replay(params_version="v1")
    for _ in range(3):
        _won(me, replay, 2.2, (2.1, 2.3))
    found = highlights_out(highlights(me.account, MatchFormat.DOUBLES))
    assert {item.opponent_rating for item in found.best_wins.matches} == {2.2}


def _population(
    count: int,
    rating: float,
    *,
    born: int = 1990,
    division: str = "womens",
    **values: Any,
) -> list[Player]:
    players: list[Player] = PlayerFactory.create_batch(
        count, birth_year=born, birth_month=1, gender_division=division
    )
    for player in players:
        rate(player, rating, **values)
    return players


def test_the_spread_holds_players_whose_real_rating_is_below_2() -> None:
    """``disclosure`` refuses a rating outside 2.0 to 8.0."""
    for rating in (1.4, 3.2, 3.7):
        _population(20, rating, params_version="v2")
    _, spread = rating_spreads()
    assert isinstance(spread.chart, PublishedChart)
    low = spread.chart.groups[0]
    assert isinstance(low, BandGroup)
    assert low.rating_from == 2.0


def test_the_details_hold_shown_ratings() -> None:
    for born, division in ((2000, "womens"), (1990, "mens"), (1960, "mens")):
        _population(30, 1.4, born=born, division=division, params_version="v2")
    groups = [
        group
        for detail in rating_details(DAY)
        if isinstance(detail.chart, PublishedChart)
        for group in detail.chart.groups
    ]
    assert len(groups) == 5  # Three by age and two by division.
    for group in groups:
        assert isinstance(group, RatingGroup)
        assert group.median == round(open_engine.shown_rating(1.4), 1)


def _monthly_chart(median: float, middle_high: float, version: EngineVersion) -> None:
    CommunityRelease.objects.create(
        cadence=ReleaseCadence.MONTHLY,
        released_on=DAY,
        large_enough={},
        charts=[
            asdict(
                PublishedChart(
                    chart=CommunityChart.RATINGS_BY_DIVISION,
                    rating_format=DOUBLES,
                    demonstration=True,
                    groups=(
                        RatingGroup(
                            name="womens",
                            size=SizeRange.FROM_50,
                            median=median,
                            middle_low=2.0,
                            middle_high=middle_high,
                        ),
                    ),
                    version=version,
                )
            )
        ],
    )


@pytest.mark.parametrize(
    ("params_version", "expected"),
    # Real 1.9 is shown as 2.15: above the median by the margin.
    [("v2", Standing.TOP_50), ("v1", Standing.MIDDLE_OR_BELOW)],
)
def test_the_group_standing_compares_the_sent_rating(
    params_version: str, expected: Standing
) -> None:
    me, *_ = _population(20, 1.9, params_version=params_version)
    state = me.rating_states.get()
    _monthly_chart(
        2.1,
        2.4,
        EngineVersion(
            engine_version=state.engine_version,
            parameters_version=state.parameter_fingerprint,
        ),
    )
    assert group_standings(me.account, DOUBLES).division.standing == expected


def test_no_group_standing_across_a_change_of_parameter_set() -> None:
    """A chart from before the recompute never meets a rating from after it.
    The next monthly release gives a standing again (ADR 0178)."""
    me, *_ = _population(20, 3.4, params_version="v2", parameter_fingerprint=V2)
    state = me.rating_states.get()
    old, new = (
        EngineVersion(engine_version=state.engine_version, parameters_version=found)
        for found in (V1, V2)
    )

    _monthly_chart(3.6, 3.9, old)
    division = group_standings(me.account, DOUBLES).division
    assert (division.standing, division.reason) == (None, NoStanding.UNAVAILABLE)

    CommunityRelease.objects.all().delete()
    _monthly_chart(3.1, 3.6, new)
    assert group_standings(me.account, DOUBLES).division.standing == Standing.TOP_50
