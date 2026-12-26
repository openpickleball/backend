"""The engine behavior the score simulation rests on (#736, ADR 0160).

These tests observe the installed engine through its public API and compute no
rating math: loading the saved state is the one right way to ask, and the
shorter ways are wrong or refused. A failure after an engine upgrade means
ADR 0160 must be read again. The application's own code is tested in
``test_engine_adapter_simulation.py`` and ``test_rating_simulation_api.py``.
Made-up players and matches only.
"""

import json
from collections.abc import Mapping, Sequence
from datetime import date, timedelta
from itertools import pairwise
from typing import Any

import open_engine
import pytest

from apps.events.models import EventKind
from apps.events.tests.factories import EventFactory
from apps.matches.models import MatchFormat, Team
from apps.ratings.engine_adapter import load_config
from apps.ratings.models import EngineSnapshot, RatingHistory, RatingState
from apps.ratings.services import LiveUpdateOutcome, update_ratings_for_match
from apps.ratings.tests.builders import PLAYED_ON, saved_match

SINGLES = open_engine.RatingFormat.SINGLES
DOUBLES = open_engine.RatingFormat.DOUBLES
MIXED_DOUBLES = open_engine.RatingFormat.MIXED_DOUBLES
LEAGUE = open_engine.MatchType.LEAGUE
SELF_REPORTED = open_engine.MatchType.SELF_REPORTED

CONFIG = load_config()
FIRST_DAY = date(2026, 1, 1)
EARLIER_MATCHES = 30
TODAY = FIRST_DAY + timedelta(days=EARLIER_MATCHES)

FAVORITES = ("PA", "PB")
UNDERDOGS = ("PC", "PD")
# The favorites win every earlier match by about this much.
USUAL_SCORES = ((11, 3), (11, 3), (11, 2))


def engine_match(
    match_id: str,
    team_a: tuple[str, ...],
    team_b: tuple[str, ...],
    score: tuple[int, int],
    *,
    played_on: date = TODAY,
    match_type: open_engine.MatchType = LEAGUE,
    rating_format: open_engine.RatingFormat | None = None,
) -> open_engine.Match:
    """One game to 11, confirmed by every player."""
    if rating_format is None:
        rating_format = SINGLES if len(team_a) == 1 else DOUBLES
    return open_engine.Match(
        match_id=match_id,
        team_a=team_a,
        team_b=team_b,
        games=(score,),
        played_on=played_on,
        rating_format=rating_format,
        match_type=match_type,
        confirmed_by=frozenset((*team_a, *team_b)),
    )


def settled_engine(
    favorites: tuple[str, ...] = FAVORITES,
    underdogs: tuple[str, ...] = UNDERDOGS,
    *,
    extra: Sequence[open_engine.Match] = (),
) -> open_engine.RatingEngine:
    """The engine after a replay in which the favorites always won clearly."""
    ledger = [
        engine_match(
            f"M{day}",
            favorites,
            underdogs,
            USUAL_SCORES[day % len(USUAL_SCORES)],
            played_on=FIRST_DAY + timedelta(days=day),
        )
        for day in range(EARLIER_MATCHES)
    ]
    return open_engine.replay([*ledger, *extra], cfg=CONFIG, as_of=TODAY)


def _simulate(
    snapshot: Mapping[str, object], match: open_engine.Match
) -> open_engine.MatchResult:
    """What ``match`` would do, recorded on a copy that is thrown away."""
    return open_engine.RatingEngine.from_snapshot(snapshot, CONFIG).record(match)


def _delta(
    snapshot: Mapping[str, object], score: tuple[int, int], **kwargs: Any
) -> float:
    """The first favorite's simulated change for one score."""
    result = _simulate(
        snapshot, engine_match("simulation", FAVORITES, UNDERDOGS, score, **kwargs)
    )
    assert result.counted
    return result.deltas["PA"]


def _only_players(
    snapshot: Mapping[str, object], keep: tuple[str, ...]
) -> dict[str, object]:
    """A copy of ``snapshot`` holding only the player records in ``keep``."""
    copy: dict[str, Any] = json.loads(json.dumps(snapshot))
    copy["players"] = [row for row in copy["players"] if row["id"] in keep]
    assert len(copy["players"]) == len(keep)
    return copy


@pytest.mark.parametrize(
    ("favorites", "underdogs"),
    [(FAVORITES, UNDERDOGS), (("PA",), ("PC",))],
    ids=["doubles", "singles"],
)
def test_a_simulation_equals_the_real_change_and_leaves_the_state_alone(
    favorites: tuple[str, ...], underdogs: tuple[str, ...]
) -> None:
    engine = settled_engine(favorites, underdogs)
    snapshot = engine.to_snapshot()
    before = json.dumps(snapshot)

    simulated = _simulate(
        snapshot, engine_match("simulation", favorites, underdogs, (11, 7))
    )

    assert json.dumps(snapshot) == before
    assert json.dumps(engine.to_snapshot()) == before
    real = engine.record(engine_match("real", favorites, underdogs, (11, 7)))
    assert set(simulated.deltas) == {*favorites, *underdogs}
    assert all(delta != 0 for delta in simulated.deltas.values())
    assert simulated.deltas == real.deltas


def test_a_small_engine_overstates_a_settled_players_change() -> None:
    """The way predictions ask the engine (ADR 0146) is wrong for a change."""
    settled = settled_engine()
    small = open_engine.RatingEngine(CONFIG)
    for code in (*FAVORITES, *UNDERDOGS):
        rating = settled.state(code, DOUBLES).rating
        seed = open_engine.RatingState(rating=rating, rd=CONFIG.new_player_rd)
        small.add_player(open_engine.Player(id=code, ratings={DOUBLES: seed}))

    match = engine_match("simulation", FAVORITES, UNDERDOGS, (11, 7))
    wrong = small.record(match).deltas["PA"]
    right = _simulate(settled.to_snapshot(), match).deltas["PA"]

    assert wrong / right == pytest.approx(5, rel=0.05)


def test_a_player_cannot_be_added_with_their_true_rating_deviation() -> None:
    state = settled_engine().state("PA", DOUBLES)
    assert state.rd < CONFIG.new_player_rd
    seed = open_engine.RatingState(rating=state.rating, rd=state.rd)

    with pytest.raises(open_engine.InvalidSeedError):
        open_engine.RatingEngine(CONFIG).add_player(
            open_engine.Player(id="PA", ratings={DOUBLES: seed})
        )


def test_a_snapshot_cut_to_the_matchs_players_is_refused() -> None:
    four = (*FAVORITES, *UNDERDOGS)
    strangers = engine_match("strangers", ("PE", "PF"), ("PG", "PH"), (11, 5))
    met_nobody_else = settled_engine(extra=[strangers]).to_snapshot()
    met_others = settled_engine(
        extra=[engine_match("others", ("PA", "PE"), ("PC", "PF"), (11, 5))]
    ).to_snapshot()

    # The cut itself is a valid snapshot: only the missing people break it.
    open_engine.RatingEngine.from_snapshot(_only_players(met_nobody_else, four), CONFIG)
    with pytest.raises(open_engine.SnapshotError):
        open_engine.RatingEngine.from_snapshot(_only_players(met_others, four), CONFIG)


def test_a_clear_favorite_can_win_and_lose_rating() -> None:
    snapshot = settled_engine().to_snapshot()

    shutout, usual, closer, close, loss = (
        _delta(snapshot, score)
        for score in ((11, 0), (11, 3), (11, 7), (11, 9), (9, 11))
    )

    assert shutout > 0 > usual > closer > close > loss


def test_the_match_type_changes_the_size() -> None:
    snapshot = settled_engine().to_snapshot()

    tournament, league, rec_verified, self_reported = (
        abs(_delta(snapshot, (11, 9), match_type=match_type))
        for match_type in (
            open_engine.MatchType.TOURNAMENT,
            LEAGUE,
            open_engine.MatchType.REC_VERIFIED,
            SELF_REPORTED,
        )
    )

    assert tournament > league > rec_verified > self_reported > 0
    assert tournament / self_reported == pytest.approx(2.5, rel=0.01)


def test_repeated_self_reported_matches_shrink_then_stop_counting() -> None:
    engine = settled_engine()
    sizes: list[float] = []
    for number in range(CONFIG.self_reported_max_repeats):
        snapshot = engine.to_snapshot()
        sizes.append(abs(_delta(snapshot, (11, 9), match_type=SELF_REPORTED)))
        engine.record(
            engine_match(
                f"repeat-{number}",
                FAVORITES,
                UNDERDOGS,
                (11, 9),
                match_type=SELF_REPORTED,
            )
        )

    assert len(sizes) == 4
    assert CONFIG.self_reported_repeat_window_days == 90
    for earlier, later in pairwise(sizes):
        assert later / earlier == pytest.approx(0.5, rel=0.05)

    refused = _simulate(
        engine.to_snapshot(),
        engine_match(
            "simulation", FAVORITES, UNDERDOGS, (11, 9), match_type=SELF_REPORTED
        ),
    )
    assert not refused.counted
    assert refused.reason is open_engine.RejectionReason.SELF_REPORTED_REPEAT_LIMIT
    assert refused.deltas == {}


@pytest.mark.parametrize(
    "category",
    [
        MIXED_DOUBLES,
        open_engine.RatingFormat.DOUBLES_MEN,
        open_engine.RatingFormat.DOUBLES_WOMEN,
    ],
)
def test_the_overall_doubles_change_needs_no_category(
    category: open_engine.RatingFormat,
) -> None:
    snapshot = settled_engine().to_snapshot()

    plain = _simulate(
        snapshot, engine_match("simulation", FAVORITES, UNDERDOGS, (11, 7))
    )
    in_category = _simulate(
        snapshot,
        engine_match(
            "simulation", FAVORITES, UNDERDOGS, (11, 7), rating_format=category
        ),
    )

    assert plain.parent is None
    assert in_category.parent is not None
    assert in_category.parent.deltas == plain.deltas
    assert in_category.deltas != plain.deltas


def test_earlier_self_reported_matches_count_in_every_doubles_category() -> None:
    """Why a simulation needs no category, even for self-reported matches.

    The engine counts self-reported repeats between the same two teams across
    all doubles formats together. So a plain doubles simulation sees earlier
    mixed doubles matches: its change shrinks, then stops, like the real one.
    """

    def self_reported(
        match_id: str, rating_format: open_engine.RatingFormat
    ) -> open_engine.Match:
        return engine_match(
            match_id,
            FAVORITES,
            UNDERDOGS,
            (11, 9),
            match_type=SELF_REPORTED,
            rating_format=rating_format,
        )

    engine = settled_engine()
    first = engine.record(self_reported("mixed-0", MIXED_DOUBLES))
    assert first.parent is not None
    sizes = [abs(first.parent.deltas["PA"])]
    for earlier in range(1, CONFIG.self_reported_max_repeats):
        plain = _simulate(engine.to_snapshot(), self_reported("simulation", DOUBLES))
        real = engine.record(self_reported(f"mixed-{earlier}", MIXED_DOUBLES))

        assert real.parent is not None
        assert plain.deltas == real.parent.deltas
        sizes.append(abs(plain.deltas["PA"]))

    assert all(later < earlier for earlier, later in pairwise(sizes))
    assert sizes[-1] > 0

    plain = _simulate(engine.to_snapshot(), self_reported("simulation", DOUBLES))
    real = engine.record(self_reported("mixed-last", MIXED_DOUBLES))
    for refused in (plain, real):
        assert not refused.counted
        assert refused.reason is open_engine.RejectionReason.SELF_REPORTED_REPEAT_LIMIT
        assert refused.deltas == {}


def test_a_snapshot_from_another_engine_version_is_refused() -> None:
    """Why a simulation has no answer right after an engine upgrade.

    The stored snapshot names the engine that made it, and another version
    refuses it. Until the first full replay on the new engine stores a new
    snapshot, there is nothing to simulate from.
    """
    snapshot = settled_engine().to_snapshot()
    untouched = dict(snapshot)
    other_version = {**snapshot, "engine_version": "1.0.0"}
    assert untouched["engine_version"] == open_engine.__version__ != "1.0.0"

    open_engine.RatingEngine.from_snapshot(untouched, CONFIG)
    with pytest.raises(open_engine.SnapshotError, match="engine_version"):
        open_engine.RatingEngine.from_snapshot(other_version, CONFIG)


def _stored_rows() -> list[list[dict[str, Any]]]:
    return [
        [dict(row) for row in EngineSnapshot.objects.order_by("pk").values()],
        [dict(row) for row in RatingState.objects.order_by("pk").values()],
        [dict(row) for row in RatingHistory.objects.order_by("pk").values()],
    ]


@pytest.mark.django_db
@pytest.mark.parametrize("match_format", [MatchFormat.DOUBLES, MatchFormat.SINGLES])
def test_a_simulation_from_the_stored_snapshot_equals_the_stored_change(
    match_format: MatchFormat,
) -> None:
    event = EventFactory.create(kind=EventKind.TOURNAMENT)
    next_day = PLAYED_ON + timedelta(days=1)
    first, players = saved_match(match_format=match_format, event=event)
    second, _ = saved_match(
        match_format=match_format,
        event=event,
        players=players,
        played_on=next_day,
        games=((11, 7),),
        best_of=1,
    )
    assert update_ratings_for_match(first.pk) == LiveUpdateOutcome.UPDATED
    before = _stored_rows()

    # Plain doubles, though the real match is mixed: no category is asked for.
    team_a, team_b = (
        tuple(sorted(str(player.public_code) for player in players[team]))
        for team in (Team.A, Team.B)
    )
    simulated = _simulate(
        EngineSnapshot.objects.get().snapshot,
        engine_match(
            "simulation",
            team_a,
            team_b,
            (11, 7),
            played_on=next_day,
            match_type=open_engine.MatchType.TOURNAMENT,
        ),
    )

    assert _stored_rows() == before
    assert update_ratings_for_match(second.pk) == LiveUpdateOutcome.UPDATED
    stored = {
        str(row.player.public_code): row.delta
        for row in RatingHistory.objects.filter(
            match=second, rating_format=match_format.value
        ).select_related("player")
    }
    assert set(stored) == {*team_a, *team_b}
    assert simulated.deltas == stored
