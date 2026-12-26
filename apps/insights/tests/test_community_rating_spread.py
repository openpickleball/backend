"""The rating spread in the weekly release (#723, ADR 0153).

The size rules have their own tests (``test_disclosure.py``). These check
which ratings go into the release, what it stores, and when a player who
leaves is gone. Made-up players only.
"""

import json
import logging
from collections.abc import Callable
from datetime import date, timedelta
from typing import Any

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from apps.accounts.deletion import delete_account
from apps.insights.community import (
    rating_spreads,
    release_charts,
    weekly_charts,
    withdraw_chart,
)
from apps.insights.disclosure import MIXED_VERSIONS, CommunityChart
from apps.insights.models import ReleaseCadence
from apps.insights.tests.community_data import matches, rate, rated, stored
from apps.matches.models import RatingFormat
from apps.players.models import Player, Visibility
from apps.players.services import update_privacy
from apps.players.tests.factories import PlayerFactory
from apps.ratings.models import RatingState
from apps.ratings.tests.factories import make_replay

pytestmark = pytest.mark.django_db

MONDAY = date(2026, 6, 29)
SUNDAY = MONDAY + timedelta(days=6)
NEXT_MONDAY = MONDAY + timedelta(days=7)
SINGLES = RatingFormat.SINGLES
DOUBLES = RatingFormat.DOUBLES
FEWER = {"at_least": None, "fewer_than": 10}
VERSION = {"engine_version": "9.9.9", "parameters_version": "0123456789abcdef"}


def release(today: date = MONDAY) -> None:
    release_charts(ReleaseCadence.WEEKLY, weekly_charts, today=today)


def spreads() -> dict[str, dict[str, Any]]:
    """The stored spread of each format, in the stored order."""
    return {
        chart["rating_format"]: chart
        for chart in stored().charts
        if chart["chart"] == "rating_spread"
    }


def shown(rating_format: str = DOUBLES) -> dict[str, int]:
    """The name and the rounded count of each band."""
    chart = spreads()[rating_format]
    assert chart["status"] == "published"
    return {band["name"]: band["count"]["at_least"] for band in chart["groups"]}


def fifty_players() -> list[Player]:
    """The fewest players a spread needs, in three bands."""
    return [*rated(20, 3.0), *rated(20, 3.5), *rated(10, 4.0)]


def leave_rankings(player: Player) -> None:
    update_privacy(
        player=player,
        actor=player.account,
        changes={"ranking_visibility": Visibility.PRIVATE},
    )


# What the release holds


def test_cs09_the_release_holds_a_spread_of_each_format() -> None:
    for count, rating in ((12, 2.7), (25, 3.2), (31, 4.4)):
        rated(count, rating, SINGLES)
    for count, rating in ((45, 3.9), (14, 5.0), (10, 6.1)):
        rated(count, rating)

    release()

    assert list(spreads()) == ["singles", "doubles"]
    assert shown(SINGLES) == {"2.0 to 3.0": 10, "3.0 to 3.5": 20, "3.5 to 8.0": 30}
    assert shown(DOUBLES) == {"2.0 to 4.0": 40, "4.0 to 5.5": 10, "5.5 to 8.0": 10}
    assert spreads()["singles"]["groups"][0] == {
        "name": "2.0 to 3.0",
        "rating_from": 2.0,
        "rating_to": 3.0,
        "count": {"at_least": 10, "fewer_than": None},
    }


def test_cs06_one_player_counts_in_each_format_they_have_a_rating_in() -> None:
    # The same rating in both: neither format may swallow the other's.
    for player in fifty_players():
        rate(player, 3.0, SINGLES)

    release()

    assert sum(shown(DOUBLES).values()) == 50
    singles = spreads()["singles"]
    assert (singles["status"], singles["progress"]) == ("sparse", None)


def test_cs06_a_category_rating_is_never_counted() -> None:
    players = [*rated(20, 3.0), *rated(20, 3.5), *rated(9, 4.0)]
    for category in (
        RatingFormat.MIXED_DOUBLES,
        RatingFormat.DOUBLES_MEN,
        RatingFormat.DOUBLES_WOMEN,
    ):
        rated(2, 4.0, category)
        rate(players[0], 5.0, category)

    release()

    assert spreads()["doubles"]["progress"] == {
        "so_far": {"at_least": 40, "fewer_than": None},
        "minimum": 50,
    }
    assert spreads()["singles"]["progress"]["so_far"] == FEWER


def test_cs25_the_spreads_are_demonstrations_and_the_match_charts_are_not() -> None:
    fifty_players()

    release()

    assert [
        (chart["chart"], chart["rating_format"], chart["demonstration"])
        for chart in stored().charts
    ] == [
        ("rating_spread", "singles", True),
        ("rating_spread", "doubles", True),
        ("matches_by_month", None, False),
        ("matches_by_weekday", None, False),
        ("matches_by_format", None, False),
        ("live_predictions", None, True),
        ("upset_rate", None, True),
    ]


# Who is counted


def _provisional(player: Player) -> None:
    state = RatingState.objects.get(player=player)
    state.live_updates_since_recalculation = 1
    state.save()


def _never_replayed(player: Player) -> None:
    state = RatingState.objects.get(player=player)
    state.calculated_as_of = None
    state.live_updates_since_recalculation = 1
    state.save()


def _not_established(player: Player) -> None:
    state = RatingState.objects.get(player=player)
    state.established = False
    state.save()


def _inactive(player: Player) -> None:
    player.account.is_active = False
    player.account.save(update_fields=["is_active"])


def _delete(player: Player) -> None:
    delete_account(player.account, actor=player.account)


@pytest.mark.parametrize(
    "change", [_provisional, _never_replayed, _not_established, _inactive]
)
def test_cs01_only_the_percentile_population_is_counted(
    change: Callable[[Player], None],
) -> None:
    players = fifty_players()
    release()
    before = stored().charts
    assert spreads()["doubles"]["status"] == "published"

    change(players[0])

    release(SUNDAY)
    assert stored().charts == before
    release(NEXT_MONDAY)
    assert spreads()["doubles"]["progress"] == {
        "so_far": {"at_least": 40, "fewer_than": None},
        "minimum": 50,
    }


def test_cs03_a_player_under_18_is_not_counted() -> None:
    for count, rating in ((20, 3.0), (20, 3.5), (9, 4.0)):
        rated(count, rating)
    rated(5, 3.0, minor=True)

    release()

    # Under the minimum, so none of the five counts.
    assert spreads()["doubles"]["progress"]["so_far"]["at_least"] == 40

    rated(1, 4.0)
    release(NEXT_MONDAY)
    assert spreads()["doubles"]["status"] == "published"


@pytest.mark.parametrize("leave", [leave_rankings, _delete])
def test_cs05_a_player_who_leaves_is_gone_at_the_next_release(
    leave: Callable[[Player], None],
) -> None:
    players = fifty_players()
    release()
    before = stored().charts

    leave(players[0])

    # Not before: a changed setting never causes a release (CS21).
    assert stored().charts == before
    release(SUNDAY)
    assert stored().charts == before

    release(NEXT_MONDAY)
    assert spreads()["doubles"]["status"] == "sparse"


# Sizes


@pytest.mark.parametrize(
    ("count", "so_far"),
    [
        (9, FEWER),
        (10, {"at_least": 10, "fewer_than": None}),
        (49, {"at_least": 40, "fewer_than": None}),
    ],
)
def test_cs17_a_sparse_spread_shows_rounded_progress(
    count: int, so_far: dict[str, int | None]
) -> None:
    rated(count, 3.0)

    release()

    chart = spreads()["doubles"]
    assert chart["status"] == "sparse"
    assert "groups" not in chart
    assert chart["progress"] == {"so_far": so_far, "minimum": 50}


def test_cs11_a_spread_opens_at_50_players_and_cs16_needs_three_bands() -> None:
    fifty_players()
    rated(50, 3.0, SINGLES)

    release()

    assert spreads()["doubles"]["status"] == "published"
    singles = spreads()["singles"]
    assert (singles["status"], singles["progress"]) == ("sparse", None)


def test_cs14_a_band_of_9_is_merged_and_every_band_has_10() -> None:
    for count, rating in ((20, 3.0), (9, 3.5), (20, 4.0), (20, 5.0), (9, 7.9)):
        rated(count, rating)

    release()

    # 9 and 20 make the second band, and 20 and 9 the last one.
    assert shown() == {"2.0 to 3.5": 20, "3.5 to 4.5": 20, "4.5 to 8.0": 20}


# What is stored


def test_cs22_the_release_stores_the_versions_of_the_ratings() -> None:
    fifty_players()

    release()

    assert spreads()["doubles"]["status"] == "published"
    assert spreads()["doubles"]["version"] == VERSION
    assert spreads()["singles"]["status"] == "sparse"
    assert spreads()["singles"]["version"] == VERSION


def test_cs17_nobody_looks_like_fewer_than_10_with_the_versions_too() -> None:
    make_replay(engine_version="1.0.0", parameter_fingerprint="fedcba9876543210")
    make_replay()
    release()
    nobody = spreads()

    rated(9, 3.0)
    release(NEXT_MONDAY)

    assert nobody["doubles"]["version"] == VERSION
    assert spreads() == nobody


def test_cs22_with_no_replay_there_is_no_version() -> None:
    release()

    assert [chart["version"] for chart in spreads().values()] == [None, None]


@pytest.mark.parametrize("rating_format", [SINGLES, DOUBLES])
@pytest.mark.parametrize(
    "other",
    [{"engine_version": "9.9.10"}, {"parameter_fingerprint": "fedcba9876543210"}],
)
def test_cs22_two_versions_fail_the_run_and_leave_the_last_release(
    rating_format: str, other: dict[str, str]
) -> None:
    rated(1, 3.0)
    release()
    before = stored()
    rate(PlayerFactory.create(), 3.0, rating_format, **other)

    with pytest.raises(ValueError, match=MIXED_VERSIONS) as caught:
        release(NEXT_MONDAY)

    assert str(caught.value) == MIXED_VERSIONS
    assert (stored().released_on, stored().charts) == (MONDAY, before.charts)


def test_cs22_no_exact_count_rating_or_player_is_stored_or_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    players = [*rated(23, 3.1234), *rated(37, 3.6789), *rated(41, 4.4321)]

    with caplog.at_level(logging.DEBUG):
        release()

    row = stored()
    kept = json.dumps([row.charts, row.large_enough])
    assert shown() == {"2.0 to 3.5": 20, "3.5 to 4.0": 30, "4.0 to 8.0": 40}
    assert row.large_enough == {}
    private = {"23", "37", "41", "101", "3.1234", "3.6789", "4.4321"}
    private |= {str(player.public_code) for player in players}
    private |= {str(player.first_name) for player in players}
    for value in private:
        assert f'"{value}"' not in kept
        assert f" {value}" not in kept
    assert [record.getMessage() for record in caplog.records] == [
        "Community charts released."
    ]


def _spread_queries() -> list[str]:
    with CaptureQueriesContext(connection) as captured:
        rating_spreads()
    return [query["sql"] for query in captured]


def test_cs22_one_query_reads_both_formats_and_names_no_player() -> None:
    rated(1, 3.0)
    [few] = _spread_queries()
    rated(12, 3.0)
    rated(12, 3.0, SINGLES)

    [sql] = _spread_queries()

    assert sql == few
    selected = [part.split(" FROM ")[0] for part in sql.split("SELECT ")[1:]]
    assert len(selected) == 2
    for columns in selected:
        named = {column.split('"."')[1].split('"')[0] for column in columns.split(", ")}
        assert named == {
            "rating_format",
            "rating",
            "engine_version",
            "parameter_fingerprint",
        }


def test_cs21_withdrawing_the_spread_removes_both_formats_only() -> None:
    fifty_players()
    matches(10, MONDAY)
    release()

    assert withdraw_chart(CommunityChart.RATING_SPREAD) is True

    assert [chart["chart"] for chart in stored().charts] == [
        "matches_by_month",
        "matches_by_weekday",
        "matches_by_format",
        "live_predictions",
        "upset_rate",
    ]
    release(NEXT_MONDAY)
    assert list(spreads()) == ["singles", "doubles"]
