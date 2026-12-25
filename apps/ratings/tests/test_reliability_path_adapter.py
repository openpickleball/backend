"""The engine's reliability path beside each summary (issue #567, ADR 0163).

``run_replay`` and ``record_live`` return each rating with what would
raise its reliability, exactly as the engine gives it at the date the
summary's reliability was measured at. Made-up data only.
"""

import dataclasses
from collections.abc import Sequence
from datetime import date, timedelta

import open_engine
import pytest

from apps.events.models import EventKind
from apps.events.tests.factories import EventFactory
from apps.matches.models import GameTarget, MatchFormat, MatchType, Team
from apps.players.models import GenderDivision
from apps.ratings import engine_adapter
from apps.ratings.engine_adapter import (
    AssumedMatch,
    EngineMappingError,
    RatingSummary,
    ReliabilityPath,
    load_config,
    record_live,
    reliability_path,
    run_replay,
)
from apps.ratings.reliability import (
    RELIABLE_FROM,
    ReliabilityLevel,
    reliability_level,
)
from apps.ratings.tests.builders import MIXED, PLAYED_ON, saved_match

AS_OF = PLAYED_ON + timedelta(days=40)
THREE_GAMES = ((11, 5), (8, 11), (11, 9))
MENS_SINGLES = {Team.A: (GenderDivision.MENS,), Team.B: (GenderDivision.MENS,)}


def _singles(
    number: int,
    team_a: str,
    team_b: str,
    *,
    match_type: open_engine.MatchType = open_engine.MatchType.TOURNAMENT,
) -> open_engine.Match:
    return open_engine.Match(
        match_id=f"M{number}",
        team_a=(team_a,),
        team_b=(team_b,),
        games=THREE_GAMES,
        played_on=PLAYED_ON + timedelta(days=number),
        rating_format=open_engine.RatingFormat.SINGLES,
        match_type=match_type,
        best_of=3,
        sequence=number,
        confirmed_by=frozenset({team_a, team_b}),
    )


def _mixed_ledger() -> list[open_engine.Match]:
    """P0 plays 15 tournament matches against new people, and S0 plays 15
    self-reported ones, so the ledger holds every kind of rating."""
    ledger = [_singles(day, "P0", f"P{day + 1}") for day in range(15)]
    ledger += [
        _singles(
            day + 15,
            "S0",
            f"S{day + 1}",
            match_type=open_engine.MatchType.SELF_REPORTED,
        )
        for day in range(15)
    ]
    return ledger


def _counts(path: ReliabilityPath) -> tuple[int | None, ...]:
    return (
        path.verified_matches_needed,
        path.matches_needed_new_contacts,
        path.matches_needed_same_contacts,
    )


def _path(summary: RatingSummary) -> ReliabilityPath:
    assert summary.reliability_path is not None
    return summary.reliability_path


def _replayed(ledger: Sequence[open_engine.Match]) -> dict[str, RatingSummary]:
    return {s.player_id: s for s in run_replay(list(ledger), AS_OF).summaries}


def _engine_path(**changes: object) -> open_engine.ReliabilityPath:
    engine = open_engine.replay(
        [_singles(1, "P1", "P2")], cfg=load_config(), as_of=AS_OF
    )
    path = engine.reliability_path("P1", open_engine.RatingFormat.SINGLES)
    return dataclasses.replace(path, **changes)  # type: ignore[arg-type]


def test_a_path_converts_to_plain_data() -> None:
    engine_path = _engine_path()

    path = reliability_path(engine_path)

    assumed = engine_path.assumed_match
    assert path == ReliabilityPath(
        target=engine_path.target,
        verified_matches_needed=engine_path.verified_matches_needed,
        matches_needed_new_contacts=engine_path.matches_needed_new_contacts,
        matches_needed_same_contacts=engine_path.matches_needed_same_contacts,
        connectivity_capped=False,
        assumed_match=AssumedMatch(
            match_type="league",
            best_of=3,
            games_played=3,
            game_target=GameTarget.ELEVEN,
            effective_weight=assumed.effective_weight,
            played_on=AS_OF,
        ),
    )
    assert type(path.assumed_match.match_type) is str
    assert type(path.assumed_match.played_on) is date
    assert path.target == RELIABLE_FROM


def test_a_count_the_engine_cannot_give_stays_null() -> None:
    path = reliability_path(
        _engine_path(
            matches_needed_new_contacts=None,
            matches_needed_same_contacts=None,
            connectivity_capped=True,
        )
    )

    assert path.matches_needed_new_contacts is None
    assert path.matches_needed_same_contacts is None
    assert path.connectivity_capped is True


@pytest.mark.parametrize("match_type", list(open_engine.MatchType))
def test_every_engine_match_type_has_a_backend_value(
    match_type: open_engine.MatchType,
) -> None:
    assumed = dataclasses.replace(_engine_path().assumed_match, match_type=match_type)

    path = reliability_path(_engine_path(assumed_match=assumed))

    assert path.assumed_match.match_type in MatchType.values


def test_an_unknown_match_type_is_refused() -> None:
    assumed = dataclasses.replace(
        _engine_path().assumed_match,
        match_type="exhibition",  # type: ignore[arg-type]
    )

    with pytest.raises(EngineMappingError, match="match type"):
        reliability_path(_engine_path(assumed_match=assumed))


def test_a_replay_gives_every_rating_the_engines_own_path() -> None:
    ledger = _mixed_ledger()

    run = run_replay(ledger, AS_OF)

    engine = open_engine.replay(ledger, cfg=load_config(), as_of=AS_OF)
    assert len(run.summaries) == 32
    for summary in run.summaries:
        assert summary.reliability_path == reliability_path(
            engine.reliability_path(
                summary.player_id, open_engine.RatingFormat(summary.rating_format)
            )
        )


def test_the_path_of_a_new_a_self_reported_and_an_established_player() -> None:
    found = _replayed(_mixed_ledger())

    # One verified match: two more, and more than that to reach the target.
    verified, new_contacts, same_contacts = _counts(_path(found["P1"]))
    assert verified == 2
    assert new_contacts is not None
    assert same_contacts is not None
    assert 2 < new_contacts <= same_contacts
    # Self-reported matches never count as verified.
    self_reported = _counts(_path(found["S0"]))
    assert self_reported[0] == 3
    assert all(count is not None and count >= 3 for count in self_reported)
    assert found["P0"].established
    assert _counts(_path(found["P0"])) == (0, 0, 0)


def test_the_counts_are_all_zero_exactly_when_the_level_is_reliable() -> None:
    assert load_config().established_reliability_threshold == RELIABLE_FROM
    levels = set()

    for summary in run_replay(_mixed_ledger(), AS_OF).summaries:
        level = reliability_level(summary.reliability, established=summary.established)
        levels.add(level)
        assert (_counts(_path(summary)) == (0, 0, 0)) is (
            level is ReliabilityLevel.RELIABLE
        )

    assert ReliabilityLevel.RELIABLE in levels
    assert len(levels) > 1


def test_a_player_held_down_by_connectivity_has_null_counts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = dataclasses.replace(
        load_config(), connectivity_reliability_cap=50.0, params_version=None
    )
    monkeypatch.setattr(engine_adapter, "load_config", lambda: config)

    # X1 and X2 never play anyone in the main network, P0's.
    ledger = [*_mixed_ledger()[:15], _singles(16, "X1", "X2")]

    path = _path(_replayed(ledger)["X1"])

    assert path.connectivity_capped is True
    assert _counts(path) == (2, None, None)


def _assert_live_paths(update: engine_adapter.LiveUpdate) -> None:
    engine = open_engine.RatingEngine.from_snapshot(update.snapshot, load_config())
    assert update.summaries
    for summary, _ in update.summaries:
        rating_format = open_engine.RatingFormat(summary.rating_format)
        dates = [d for d in (summary.calculated_as_of, summary.last_played) if d]
        expected = engine.reliability_path(
            summary.player_id, rating_format, as_of=max(dates)
        )
        assert summary.reliability_path == reliability_path(expected)


@pytest.mark.django_db
def test_a_first_live_update_gives_the_engines_own_path() -> None:
    match, _ = saved_match(
        divisions=MIXED, event=EventFactory.create(kind=EventKind.TOURNAMENT)
    )

    update = record_live(None, match)

    assert {s.rating_format for s, _ in update.summaries} == {
        "doubles",
        "mixed_doubles",
    }
    _assert_live_paths(update)
    for summary, _ in update.summaries:
        assert _path(summary).assumed_match.played_on == PLAYED_ON


@pytest.mark.django_db
@pytest.mark.parametrize("days_after_the_replay", [-5, 5])
def test_a_live_update_after_a_replay_measures_at_the_ratings_date(
    days_after_the_replay: int,
) -> None:
    match, _ = saved_match(
        match_format=MatchFormat.SINGLES,
        divisions=MENS_SINGLES,
        event=EventFactory.create(kind=EventKind.TOURNAMENT),
        played_on=AS_OF + timedelta(days=days_after_the_replay),
    )
    replayed = run_replay([_singles(1, "P1", "P2")], AS_OF)

    update = record_live(replayed.snapshot, match)

    _assert_live_paths(update)
    for summary, _ in update.summaries:
        assert _path(summary).assumed_match.played_on == max(AS_OF, match.played_on)
