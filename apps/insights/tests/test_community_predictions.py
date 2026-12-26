"""Live predictions and the upset rate in the weekly release (#735, ADR 0164).

The size rules have their own tests (``test_disclosure.py``). These check
which stored chances go into the charts, for which team, and what a release
keeps. Made-up matches only.
"""

import json
import logging
from collections.abc import Callable
from datetime import date, timedelta
from typing import Any

import pytest
from django.db import connection, models
from django.db.models import F
from django.test.utils import CaptureQueriesContext

from apps.insights import community
from apps.insights.community import (
    chosen_team,
    prediction_charts,
    release_charts,
    weekly_charts,
    withdraw_chart,
)
from apps.insights.disclosure import (
    MIXED_VERSIONS,
    CommunityChart,
    PredictedMatches,
    PublishedPredictions,
    WithheldChart,
)
from apps.insights.models import ReleaseCadence
from apps.insights.tests.community_data import (
    matches,
    play_game,
    predicted_matches,
    store_update,
    stored,
)
from apps.matches.models import (
    FlagReason,
    Game,
    Match,
    MatchFlag,
    MatchFormat,
    MatchStatus,
    RatingFormat,
    Team,
)
from apps.matches.tests.factories import MatchFactory, confirm_both_teams, raw_update
from apps.ratings.engine_adapter import engine_version
from apps.ratings.models import MatchUpdate, RatingReplay
from apps.ratings.services import recompute_ratings
from apps.ratings.tests.factories import make_replay

pytestmark = pytest.mark.django_db

MONDAY = date(2026, 6, 29)
NEXT_MONDAY = MONDAY + timedelta(days=7)
DAY = date(2026, 6, 1)
LIVE = CommunityChart.LIVE_PREDICTIONS
UPSETS = CommunityChart.UPSET_RATE
SINGLES, DOUBLES = MatchFormat.SINGLES, MatchFormat.DOUBLES
FEWER = {"at_least": None, "fewer_than": 20}

type Counts = dict[int, tuple[int, int]]


@pytest.fixture
def replay() -> RatingReplay:
    return make_replay()


@pytest.fixture
def counts(monkeypatch: pytest.MonkeyPatch) -> Callable[[], tuple[Counts, Counts]]:
    """The exact matches and hits that go into each chart, by the lower end
    of the chance group. No chart gives them, so they are read on the way in."""
    passed: dict[str, Counts] = {}

    def watch(name: str) -> None:
        publish = getattr(community, name)

        def watched(groups: list[PredictedMatches]) -> Any:
            passed[name] = {
                group.chance_from: (group.matches, group.hits)
                for group in groups
                if group.matches
            }
            return publish(groups)

        monkeypatch.setattr(community, name, watched)

    watch("live_predictions")
    watch("upset_rate")

    def read() -> tuple[Counts, Counts]:
        prediction_charts()
        return passed["live_predictions"], passed["upset_rate"]

    return read


def _total(found: Counts) -> int:
    return sum(number for number, _ in found.values())


def _release(today: date = MONDAY) -> None:
    release_charts(ReleaseCadence.WEEKLY, weekly_charts, today=today)


def _stored(chart: CommunityChart) -> dict[str, Any]:
    found: dict[str, Any]
    [found] = [made for made in stored().charts if made["chart"] == chart]
    return found


# Which team


def test_the_team_follows_from_the_code_alone() -> None:
    """Pinned: another rule would change the charts, so it needs a new
    METHODS_VERSION."""
    assert [chosen_team(code) for code in ("M-1", "M-2", "M-3", "M-4", "M-5")] == [
        Team.A,
        Team.B,
        Team.B,
        Team.B,
        Team.A,
    ]


def test_each_team_is_chosen_for_about_half_of_the_matches() -> None:
    chosen = [chosen_team(f"M-{number}") for number in range(1000)]

    assert 400 < chosen.count(Team.A) < 600


def test_a_list_with_every_winner_first_does_not_give_only_wins(
    replay: RatingReplay, counts: Callable[[], tuple[Counts, Counts]]
) -> None:
    """An organizer may list the winners as team A. Then counting team A
    would show that every chance came true."""
    for chance in (0.45, 0.55):
        predicted_matches(120, chance, replay, wins=120, team=Team.A)

    live, _ = counts()

    assert _total(live) == 240
    for number, wins in live.values():
        assert 0.2 < wins / number < 0.8


def test_the_team_does_not_depend_on_who_won(
    replay: RatingReplay, counts: Callable[[], tuple[Counts, Counts]]
) -> None:
    predicted_matches(23, 0.35, replay, wins=9, team=Team.A)
    predicted_matches(17, 0.72, replay, wins=11, team=Team.B)
    before = counts()

    games: models.QuerySet[Any] = models.QuerySet(Game)
    games.update(team_a_score=F("team_b_score"), team_b_score=F("team_a_score"))

    for was, now in zip(before, counts(), strict=True):
        assert now == {
            group: (number, number - wins) for group, (number, wins) in was.items()
        }


def test_the_upset_rate_is_about_the_team_with_the_lower_chance(
    replay: RatingReplay, counts: Callable[[], tuple[Counts, Counts]]
) -> None:
    for team in Team:
        predicted_matches(10, 0.25, replay, wins=3, team=team)
        # The other team has 0.35, and won 1 of these.
        predicted_matches(10, 0.65, replay, wins=9, team=team)

    _, upsets = counts()

    assert upsets == {20: (20, 6), 30: (20, 2)}


# Which matches


def test_each_match_counts_once_and_a_category_row_never(
    replay: RatingReplay, counts: Callable[[], tuple[Counts, Counts]]
) -> None:
    predicted_matches(4, 0.45, replay, wins=1, format=SINGLES)
    for played in predicted_matches(
        5, 0.35, replay, wins=2, rating_format=RatingFormat.MIXED_DOUBLES
    ):
        store_update(played, 0.95, replay, RatingFormat.MIXED_DOUBLES)

    live, upsets = counts()

    assert live == {30: (5, 2), 40: (4, 1)}
    assert _total(upsets) == 9


def test_several_games_do_not_repeat_a_match(
    replay: RatingReplay, counts: Callable[[], tuple[Counts, Counts]]
) -> None:
    """The team that won more games won, not the one with more points."""
    [played] = matches(1, DAY, best_of=3)
    for number, scores in enumerate(((11, 0), (9, 11), (9, 11)), start=1):
        Game.objects.create(
            match=played,
            game_number=number,
            team_a_score=scores[0],
            team_b_score=scores[1],
        )
    store_update(played, 0.65, replay)

    _, upsets = counts()

    assert upsets == {30: (1, 1)}


def test_a_provisional_row_is_not_counted(
    replay: RatingReplay, counts: Callable[[], tuple[Counts, Counts]]
) -> None:
    predicted_matches(3, 0.45, replay)
    predicted_matches(2, 0.45, None)

    assert [_total(found) for found in counts()] == [3, 3]


@pytest.mark.parametrize(
    "status", [MatchStatus.PENDING, MatchStatus.DISPUTED, MatchStatus.VOIDED]
)
def test_cs04_a_match_that_does_not_count_is_not_counted(
    replay: RatingReplay,
    counts: Callable[[], tuple[Counts, Counts]],
    status: MatchStatus,
) -> None:
    raw_update(predicted_matches(3, 0.45, replay)[0], status=status)

    assert [_total(found) for found in counts()] == [2, 2]


def test_cs04_held_matches_are_not_counted(
    replay: RatingReplay, counts: Callable[[], tuple[Counts, Counts]]
) -> None:
    held, other, _ = predicted_matches(3, 0.45, replay)
    MatchFlag.objects.create(
        match=held, reason=FlagReason.POSSIBLE_DUPLICATE, duplicate_of=other
    )

    assert [_total(found) for found in counts()] == [1, 1]


def test_a_match_with_no_chance_or_no_winner_is_not_counted(
    replay: RatingReplay, counts: Callable[[], tuple[Counts, Counts]]
) -> None:
    predicted_matches(1, 0.45, replay)
    unknown, even, no_games = matches(3, DAY)
    play_game(unknown, Team.A)
    store_update(unknown, None, replay)
    play_game(even, None)
    store_update(even, 0.45, replay)
    store_update(no_games, 0.45, replay)

    assert [_total(found) for found in counts()] == [1, 1]


@pytest.mark.parametrize("noise", [0.0, 1e-12, -1e-12])
def test_an_even_match_is_left_out_of_the_upset_rate_only(
    replay: RatingReplay,
    counts: Callable[[], tuple[Counts, Counts]],
    noise: float,
) -> None:
    predicted_matches(4, 0.5 + noise, replay, wins=1, team=Team.A)
    predicted_matches(1, 0.4999, replay, team=Team.A)

    live, upsets = counts()

    assert _total(live) == 5
    assert upsets == {40: (1, 0)}


# The versions


@pytest.mark.parametrize(
    "other",
    [{"engine_version": "9.9.10"}, {"parameter_fingerprint": "fedcba9876543210"}],
)
def test_cs11_two_versions_fail_the_run_and_leave_the_last_release(
    replay: RatingReplay, other: dict[str, str]
) -> None:
    predicted_matches(1, 0.45, replay)
    _release()
    before = stored()
    predicted_matches(1, 0.45, make_replay(**other))

    with pytest.raises(ValueError, match=MIXED_VERSIONS):
        _release(NEXT_MONDAY)

    assert (stored().released_on, stored().charts) == (MONDAY, before.charts)


def test_two_replays_of_one_version_are_one_version(replay: RatingReplay) -> None:
    predicted_matches(1, 0.45, replay)
    predicted_matches(1, 0.45, make_replay())

    assert len(prediction_charts()) == 2


def test_cs17_no_match_looks_like_fewer_than_10_with_the_version_too(
    replay: RatingReplay,
) -> None:
    none = prediction_charts()

    predicted_matches(9, 0.45, replay)

    assert prediction_charts() == none
    for found in none:
        assert found.chart.version is not None
        assert found.chart.version.engine_version == replay.engine_version


def test_with_no_replay_the_charts_are_sparse_with_no_version() -> None:
    predicted_matches(3, 0.45, None)

    for found in prediction_charts():
        assert isinstance(found.chart, WithheldChart)
        assert found.chart.version is None
        assert found.chart.progress is not None
        assert found.chart.progress.so_far.fewer_than == 10


# The release


def test_cs11_the_charts_open_at_200_matches(replay: RatingReplay) -> None:
    predicted_matches(180, 0.45, replay, wins=60)
    predicted_matches(19, 0.35, replay, wins=5)
    for found in prediction_charts():
        assert isinstance(found.chart, WithheldChart)
        assert found.chart.progress is not None
        assert found.chart.progress.so_far.at_least == 190

    # The group of 19 becomes one of 20.
    predicted_matches(1, 0.35, replay)

    for found in prediction_charts():
        assert isinstance(found.chart, PublishedPredictions)


def test_the_weekly_release_ends_with_both_charts(replay: RatingReplay) -> None:
    predicted_matches(181, 0.45, replay, wins=60)
    predicted_matches(20, 0.35, replay, wins=5)
    predicted_matches(19, 0.25, replay, wins=19)

    _release()

    assert [chart["chart"] for chart in stored().charts][-2:] == [LIVE, UPSETS]
    live, upsets = _stored(LIVE), _stored(UPSETS)
    assert (live["status"], live["demonstration"]) == ("published", True)
    assert live["version"] == {
        "engine_version": replay.engine_version,
        "parameters_version": replay.parameter_fingerprint,
    }
    assert live["matches"] == {"at_least": 200, "fewer_than": None}
    assert live["groups"][2:5] == [
        {"name": "20 to 30", "matches": FEWER, "percentage": None, "mean_chance": None},
        {
            "name": "30 to 40",
            "matches": {"at_least": 20, "fewer_than": None},
            "percentage": 25,
            "mean_chance": 35,
        },
        {
            "name": "40 to 50",
            "matches": {"at_least": 180, "fewer_than": None},
            "percentage": 33,
            "mean_chance": 45,
        },
    ]
    # Every chance here is under 50, so both charts are about the same teams.
    assert upsets["groups"] == live["groups"][:5]
    assert stored().large_enough == {}


def test_cs22_no_exact_count_or_match_is_stored_or_logged(
    replay: RatingReplay, caplog: pytest.LogCaptureFixture
) -> None:
    played = predicted_matches(237, 0.4321, replay, wins=129)

    with caplog.at_level(logging.DEBUG):
        _release()

    kept = json.dumps(stored().charts)
    for private in ("237", "129", "4321", played[0].public_code):
        assert private not in kept
        # The SQL of the test itself is not the code's log.
        assert not any(
            private in record.getMessage()
            for record in caplog.records
            if record.name.startswith("apps.")
        )


@pytest.mark.parametrize("chart", [LIVE, UPSETS])
def test_cs21_each_chart_can_be_withdrawn(
    replay: RatingReplay, chart: CommunityChart
) -> None:
    predicted_matches(1, 0.45, replay)
    _release()

    assert withdraw_chart(chart)

    names = {made["chart"] for made in stored().charts}
    assert chart not in names
    assert {LIVE, UPSETS} - {chart} <= names


def test_both_charts_read_the_matches_in_one_query(replay: RatingReplay) -> None:
    for number in (1, 4):
        predicted_matches(number, 0.45, replay)
        with CaptureQueriesContext(connection) as captured:
            prediction_charts()

        assert len(captured) == 1
        # The players' ratings are not needed, so they are not read.
        assert '"players"' not in captured[0]["sql"]


# With the engine's own values


def _all_pairs_match(number: int) -> Match:
    played: Match = MatchFactory.create(
        status=MatchStatus.CONFIRMED,
        format=DOUBLES,
        played_on=DAY + timedelta(days=number),
    )
    confirm_both_teams(played)
    return played


def test_a_real_replays_chances_are_counted(
    counts: Callable[[], tuple[Counts, Counts]],
) -> None:
    """Nobody has a match before, so every match is even, and its result,
    which the same replay rates, never changes its own chance."""
    for number in range(3):
        _all_pairs_match(number)
    assert [_total(found) for found in counts()] == [0, 0]

    recompute_ratings()

    rows = MatchUpdate.objects.filter(rating_format=RatingFormat.DOUBLES)
    assert [row.win_probability_a for row in rows] == [0.5] * 3
    live, upsets = counts()
    assert set(live) == {50}
    assert live[50][0] == 3
    assert upsets == {}
    [found, _] = prediction_charts()
    assert found.chart.version is not None
    assert found.chart.version.engine_version == engine_version()
