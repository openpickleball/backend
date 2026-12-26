"""Live predictions and the upset rate, and their own release (#735, ADR 0164).

The size rules have their own tests (``test_disclosure.py``). These check
which stored chances go into the charts, for which team, what a release
keeps, and when the next one is made. Made-up matches only.
"""

import json
import logging
from collections.abc import Callable
from datetime import date, time, timedelta
from typing import Any

import pytest
from django.db import connection, models
from django.db.models import F
from django.test.utils import CaptureQueriesContext

from apps.accounts.deletion import delete_account
from apps.insights import community
from apps.insights.community import (
    chosen_team,
    prediction_charts,
    release_charts,
    withdraw_chart,
)
from apps.insights.disclosure import (
    MIXED_VERSIONS,
    CommunityChart,
    Disclosure,
    PredictedMatches,
    PublishedPredictions,
    WithheldChart,
)
from apps.insights.models import CommunityRelease, ReleaseCadence
from apps.insights.tests.community_data import (
    matches,
    play_game,
    predicted_matches,
    record,
    store_update,
    stored,
)
from apps.matches.models import (
    FlagReason,
    Game,
    Match,
    MatchFlag,
    MatchFormat,
    MatchParticipant,
    MatchStatus,
    RatingFormat,
    Team,
)
from apps.matches.tests.factories import MatchFactory, confirm_both_teams, raw_update
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory
from apps.ratings.engine_adapter import engine_version
from apps.ratings.models import MatchUpdate, RatingReplay
from apps.ratings.services import recompute_ratings
from apps.ratings.tests.factories import make_replay

pytestmark = pytest.mark.django_db

MONDAY = date(2026, 6, 29)
TUESDAY = MONDAY + timedelta(days=1)
NEXT_MONDAY = MONDAY + timedelta(days=7)
DAY = date(2026, 6, 1)
LIVE = CommunityChart.LIVE_PREDICTIONS
UPSETS = CommunityChart.UPSET_RATE
PREDICTIONS = ReleaseCadence.PREDICTIONS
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
        _charts()
        return passed["live_predictions"], passed["upset_rate"]

    return read


def _charts() -> list[Disclosure]:
    """The two charts, before any release."""
    made = prediction_charts(MONDAY)
    assert made is not None
    return made


def _total(found: Counts) -> int:
    return sum(number for number, _ in found.values())


def _release(today: date = MONDAY) -> None:
    release_charts(PREDICTIONS, prediction_charts, today=today)


def _stored(chart: CommunityChart) -> dict[str, Any]:
    found: dict[str, Any]
    [found] = [made for made in stored(PREDICTIONS).charts if made["chart"] == chart]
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
    before = stored(PREDICTIONS)
    predicted_matches(20, 0.45, make_replay(**other), recorded_on=TUESDAY)

    with pytest.raises(ValueError, match=MIXED_VERSIONS):
        _release(NEXT_MONDAY)

    assert (stored(PREDICTIONS).released_on, stored(PREDICTIONS).charts) == (
        MONDAY,
        before.charts,
    )


def test_two_replays_of_one_version_are_one_version(replay: RatingReplay) -> None:
    predicted_matches(1, 0.45, replay)
    predicted_matches(1, 0.45, make_replay())

    assert len(_charts()) == 2


def test_cs17_no_match_looks_like_fewer_than_10_with_the_version_too(
    replay: RatingReplay,
) -> None:
    none = _charts()

    predicted_matches(9, 0.45, replay)

    assert _charts() == none
    for found in none:
        assert found.chart.version is not None
        assert found.chart.version.engine_version == replay.engine_version


def test_with_no_replay_the_charts_are_sparse_with_no_version() -> None:
    predicted_matches(3, 0.45, None)

    for found in _charts():
        assert isinstance(found.chart, WithheldChart)
        assert found.chart.version is None
        assert found.chart.progress is not None
        assert found.chart.progress.so_far.fewer_than == 10


# The release


def test_cs11_the_charts_open_at_200_matches(replay: RatingReplay) -> None:
    predicted_matches(180, 0.45, replay, wins=60)
    predicted_matches(19, 0.35, replay, wins=5)
    for found in _charts():
        assert isinstance(found.chart, WithheldChart)
        assert found.chart.progress is not None
        assert found.chart.progress.so_far.at_least == 190

    # The group of 19 becomes one of 20.
    predicted_matches(1, 0.35, replay)

    for found in _charts():
        assert isinstance(found.chart, PublishedPredictions)


def test_the_release_holds_both_charts(replay: RatingReplay) -> None:
    predicted_matches(181, 0.45, replay, wins=60)
    predicted_matches(20, 0.35, replay, wins=5)
    predicted_matches(19, 0.25, replay, wins=19)

    _release()

    assert [chart["chart"] for chart in stored(PREDICTIONS).charts] == [LIVE, UPSETS]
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
    assert stored(PREDICTIONS).large_enough == {}


def test_cs22_no_exact_count_or_match_is_stored_or_logged(
    replay: RatingReplay, caplog: pytest.LogCaptureFixture
) -> None:
    played = predicted_matches(237, 0.4321, replay, wins=129)

    with caplog.at_level(logging.DEBUG):
        _release()

    kept = json.dumps(stored(PREDICTIONS).charts)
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

    names = {made["chart"] for made in stored(PREDICTIONS).charts}
    assert names == {LIVE, UPSETS} - {chart}


def test_both_charts_read_the_matches_in_one_query(replay: RatingReplay) -> None:
    for number in (1, 4):
        predicted_matches(number, 0.45, replay)
        with CaptureQueriesContext(connection) as captured:
            _charts()

        # The other one reads the last release's date.
        [_, captured_sql] = [query["sql"] for query in captured]
        # The players' ratings are not needed, so they are not read.
        assert '"players"' not in captured_sql


# When the next release is made


NEW = 20


def _shown() -> tuple[date, str, list[dict[str, Any]]]:
    release = stored(PREDICTIONS)
    return release.released_on, release.methods_version, release.charts


@pytest.fixture
def last(replay: RatingReplay) -> tuple[date, str, list[dict[str, Any]]]:
    """A published release of last Monday."""
    predicted_matches(180, 0.45, replay, wins=60)
    predicted_matches(20, 0.35, replay, wins=5)
    _release()
    assert _stored(LIVE)["status"] == _stored(UPSETS)["status"] == "published"
    return _shown()


type Last = tuple[date, str, list[dict[str, Any]]]


def _new(count: int, replay: RatingReplay | None, **values: Any) -> list[Match]:
    """Matches since the last release, in a group that shows."""
    return predicted_matches(
        count, 0.45, replay, **{"recorded_on": TUESDAY, "wins": count, **values}
    )


def test_the_charts_are_made_again_only_with_20_new_matches(
    replay: RatingReplay, last: Last
) -> None:
    _new(NEW - 1, replay)
    _release(NEXT_MONDAY)
    assert _shown() == last

    # The next day's run tries again.
    _new(1, replay, recorded_on=NEXT_MONDAY)
    next_day = NEXT_MONDAY + timedelta(days=1)
    _release(next_day)

    assert stored(PREDICTIONS).released_on == next_day
    assert _stored(LIVE)["groups"][4]["matches"]["at_least"] == 200


def test_a_match_recorded_on_the_day_of_the_last_release_is_not_new(
    replay: RatingReplay, last: Last
) -> None:
    """It may be in that release, so it never counts, whatever the hour."""
    _new(NEW - 1, replay)
    [played] = _new(1, replay)
    record(played, MONDAY, time.max)
    _release(NEXT_MONDAY)
    assert _shown() == last

    record(played, TUESDAY, time.min)
    _release(NEXT_MONDAY)
    assert stored(PREDICTIONS).released_on == NEXT_MONDAY


def test_a_match_recorded_before_and_replayed_after_is_not_new(
    replay: RatingReplay, last: Last
) -> None:
    _new(NEW, replay, recorded_on=DAY)

    _release(NEXT_MONDAY)

    assert _shown() == last


def test_an_even_match_is_not_new(replay: RatingReplay, last: Last) -> None:
    """It is in one of the two charts only."""
    _new(NEW - 1, replay)
    predicted_matches(NEW, 0.5, replay, recorded_on=TUESDAY)

    _release(NEXT_MONDAY)

    assert _shown() == last


@pytest.mark.parametrize("status", [MatchStatus.PENDING, MatchStatus.VOIDED, None])
def test_a_match_outside_the_charts_is_not_new(
    replay: RatingReplay, last: Last, status: MatchStatus | None
) -> None:
    """Without a status, a match that no replay rated yet."""
    _new(NEW - 1, replay)
    values = {"status": status} if status else {}
    _new(NEW, replay if status else None, **values)

    _release(NEXT_MONDAY)

    assert _shown() == last


def test_cs21_a_week_gets_one_release_with_any_number_of_new_matches(
    replay: RatingReplay, last: Last
) -> None:
    _new(3 * NEW, replay)

    _release(MONDAY + timedelta(days=6))

    assert _shown() == last


def test_the_first_release_waits_for_no_match() -> None:
    _release()

    assert stored(PREDICTIONS).released_on == MONDAY


def test_a_sparse_chart_and_its_progress_wait_too(replay: RatingReplay) -> None:
    """Else the two progress counts side by side could tell that one known
    match had even chances."""
    predicted_matches(9, 0.45, replay)
    _release()
    before = _shown()

    _new(NEW - 1, replay)
    _release(NEXT_MONDAY)
    assert _shown() == before

    _new(1, replay)
    _release(NEXT_MONDAY)
    assert _stored(LIVE)["progress"]["so_far"]["at_least"] == 20


def test_one_new_match_of_a_player_with_an_inactive_account_shows_nothing(
    replay: RatingReplay, last: Last
) -> None:
    """The accepted case that the rule makes rarer. Made again after this one
    match, the live predictions would show about what chance it had, and so
    about what rating a player has whose ratings nobody can see."""
    [played] = predicted_matches(
        1, 0.35, replay, wins=1, recorded_on=TUESDAY, format=SINGLES
    )
    player = PlayerFactory.create()
    MatchParticipant.objects.create(match=played, player=player, team=Team.A)
    player.account.is_active = False
    player.account.save(update_fields=["is_active"])

    _release(NEXT_MONDAY)
    assert _shown() == last

    CommunityRelease.objects.all().delete()
    _release(NEXT_MONDAY)
    changed = [
        group["name"]
        for group, was in zip(
            _stored(LIVE)["groups"], last[2][0]["groups"], strict=True
        )
        if group != was
    ]
    assert changed == ["30 to 40"]


def _void(played: list[Match], patch: pytest.MonkeyPatch) -> None:
    raw_update(played[0], status=MatchStatus.VOIDED)


def _delete_the_account(played: list[Match], patch: pytest.MonkeyPatch) -> None:
    player = PlayerFactory.create()
    MatchParticipant.objects.create(match=played[0], player=player, team=Team.A)
    delete_account(player.account, actor=player.account)


def _change_the_engine(played: list[Match], patch: pytest.MonkeyPatch) -> None:
    rows: models.QuerySet[Any] = models.QuerySet(MatchUpdate)
    rows.update(replay=make_replay(engine_version="9.9.10"), win_probability_a=0.15)


def _change_the_methods(played: list[Match], patch: pytest.MonkeyPatch) -> None:
    patch.setattr(community, "METHODS_VERSION", "made-up")


@pytest.mark.parametrize(
    "happened", [_void, _delete_the_account, _change_the_engine, _change_the_methods]
)
def test_nothing_else_makes_a_new_release(
    replay: RatingReplay,
    monkeypatch: pytest.MonkeyPatch,
    last: Last,
    happened: Callable[[list[Match], pytest.MonkeyPatch], None],
) -> None:
    happened(list(Match.objects.all()), monkeypatch)

    _release(NEXT_MONDAY)

    assert _shown() == last


def _with_players(match: Match, *players: Player) -> None:
    for player, team in zip(players, Team, strict=True):
        MatchParticipant.objects.create(match=match, player=player, team=team)


@pytest.mark.parametrize(
    "status", [MatchStatus.VOIDED, MatchStatus.PENDING, MatchStatus.DISPUTED]
)
def test_a_hidden_match_with_someone_else_says_nothing_through_the_date(
    replay: RatingReplay, last: Last, status: MatchStatus
) -> None:
    """Nobody else can see such a match. If it kept the new one from counting,
    a date that does not move would tell that a player has one."""
    x, y, z = PlayerFactory.create_batch(3)
    [hidden] = matches(1, DAY, format=SINGLES, status=status)
    record(hidden, DAY)
    _with_players(hidden, x, z)
    _new(NEW - 1, replay)
    [played] = _new(1, replay, format=SINGLES)
    _with_players(played, x, y)

    _release(NEXT_MONDAY)

    assert stored(PREDICTIONS).released_on == NEXT_MONDAY


@pytest.mark.parametrize(
    ("recorded_on", "played_on", "counts"),
    [
        (DAY, DAY, False),
        (MONDAY, DAY, False),
        (TUESDAY, DAY, True),
        (DAY, DAY - timedelta(days=1), True),
    ],
)
def test_the_same_players_count_unless_that_day_was_recorded_before(
    replay: RatingReplay, last: Last, recorded_on: date, played_on: date, counts: bool
) -> None:
    """The last release cannot hold a match recorded after its day."""
    players = PlayerFactory.create_batch(2)
    [first] = matches(1, played_on, format=SINGLES, status=MatchStatus.VOIDED)
    record(first, recorded_on)
    _with_players(first, *players)
    _new(NEW - 1, replay)
    [played] = _new(1, replay, format=SINGLES)
    _with_players(played, *reversed(players))

    _release(NEXT_MONDAY)

    assert (stored(PREDICTIONS).released_on == NEXT_MONDAY) is counts


def test_doubles_with_one_other_player_are_not_the_same_match(
    replay: RatingReplay, last: Last
) -> None:
    """Three of the four, and the two of a singles match, are other line-ups."""
    a, b, c, d, e = PlayerFactory.create_batch(5)
    for line_up in ((a, b, c, e), (a, b)):
        [other] = matches(1, DAY, status=MatchStatus.VOIDED)
        record(other, DAY)
        for player in line_up:
            MatchParticipant.objects.create(match=other, player=player, team=Team.A)
    _new(NEW - 1, replay)
    [played] = _new(1, replay)
    for player in (a, b, c, d):
        MatchParticipant.objects.create(match=played, player=player, team=Team.A)

    _release(NEXT_MONDAY)

    assert stored(PREDICTIONS).released_on == NEXT_MONDAY


def test_a_run_reads_the_players_in_two_queries_and_only_when_it_must(
    replay: RatingReplay, last: Last
) -> None:
    def reads() -> list[str]:
        with CaptureQueriesContext(connection) as captured:
            prediction_charts(NEXT_MONDAY)
        sql = [query["sql"] for query in captured]
        assert not any('"players_player"' in text for text in sql)
        return [text for text in sql if '"matches_matchparticipant"' in text]

    _new(NEW - 1, replay)
    assert reads() == []

    for played in _new(5, replay, format=SINGLES):
        _with_players(played, *PlayerFactory.create_batch(2))
    assert len(reads()) == 2


@pytest.mark.parametrize("withdrawn", [[LIVE], [UPSETS], [LIVE, UPSETS]])
def test_cs21_a_withdrawn_chart_waits_for_20_new_matches(
    replay: RatingReplay, last: Last, withdrawn: list[CommunityChart]
) -> None:
    for chart in withdrawn:
        assert withdraw_chart(chart)
    left = [chart for chart in last[2] if chart["chart"] not in withdrawn]

    _new(NEW - 1, replay)
    _release(NEXT_MONDAY)
    assert _shown() == (*last[:2], left)

    _new(1, replay)
    _release(NEXT_MONDAY)
    assert [chart["chart"] for chart in _shown()[2]] == [LIVE, UPSETS]
    assert stored(PREDICTIONS).released_on == NEXT_MONDAY


@pytest.mark.parametrize("new", [NEW - 1, NEW + 17])
def test_the_number_of_new_matches_is_nowhere(
    replay: RatingReplay, last: Last, caplog: pytest.LogCaptureFixture, new: int
) -> None:
    _new(new, replay)

    with caplog.at_level(logging.DEBUG, logger="apps"):
        _release(NEXT_MONDAY)

    assert [record.getMessage() for record in caplog.records] == [
        "Community charts released."
        if new >= NEW
        else "Too few new matches to release these charts again."
    ]
    assert str(new) not in json.dumps(_shown()[2])
    assert stored(PREDICTIONS).large_enough == {}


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
    [found, _] = _charts()
    assert found.chart.version is not None
    assert found.chart.version.engine_version == engine_version()
