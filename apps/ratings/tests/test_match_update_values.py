"""What the engine reports for each match, as plain data (#55, ADR 0162).

``run_replay`` returns one ``MatchUpdateValues`` for each update
``open_engine.replay_with_updates`` reports, with the engine's values
unchanged. ``record_live`` returns the same values for one live match, so
a ledger recorded live in order and the same ledger replayed agree
exactly. Made-up data only.
"""

import json
from datetime import date

import open_engine
import pytest

from apps.matches.models import MatchFormat, Team
from apps.ratings.engine_adapter import (
    MatchUpdateValues,
    PlayerMatchValues,
    counted_engine_matches,
    load_config,
    rating_summary,
    record_live,
    run_replay,
)
from apps.ratings.tests.builders import MENS_SINGLES, saved_match, varied_ledger

pytestmark = pytest.mark.django_db

AS_OF = date(2026, 4, 30)


def _by_code(
    updates: tuple[MatchUpdateValues, ...],
) -> dict[str, list[MatchUpdateValues]]:
    found: dict[str, list[MatchUpdateValues]] = {}
    for update in updates:
        found.setdefault(update.match_code, []).append(update)
    return found


def test_a_replay_run_holds_every_update_the_engine_reports() -> None:
    varied_ledger()
    matches = counted_engine_matches()

    run = run_replay(matches, AS_OF)

    reported = open_engine.replay_with_updates(
        matches, cfg=load_config(), as_of=AS_OF
    ).updates
    # Four doubles matches, three of them in a category, and two singles.
    assert len(reported) == 6 + 3
    assert run.updates == tuple(
        MatchUpdateValues(
            match_code=update.match_id,
            rating_format=update.rating_format.value,
            expected_a=update.expected_a,
            actual_a=update.actual_a,
            win_probability_a=update.win_probability_a,
            players={
                player.player_id: PlayerMatchValues(
                    rating_before=player.rating_before,
                    rating_after=player.rating_after,
                    delta=player.delta,
                    reliability_after=player.reliability_after,
                )
                for player in (*update.team_a, *update.team_b)
            },
        )
        for update in reported
    )


def test_reporting_the_updates_changes_no_replayed_rating() -> None:
    varied_ledger()
    matches = counted_engine_matches()

    run = run_replay(matches, AS_OF)

    engine = open_engine.replay(matches, cfg=load_config(), as_of=AS_OF)
    assert run.snapshot == engine.to_snapshot()
    assert {(s.player_id, s.rating_format): s for s in run.summaries} == {
        (player_id, str(rating_format.value)): rating_summary(
            engine.player_summary(player_id, rating_format),
            engine.reliability_path(player_id, rating_format),
        )
        for player_id, player in engine.players.items()
        for rating_format in player.ratings
    }


def test_matches_recorded_live_report_what_a_replay_reports() -> None:
    ledger = varied_ledger()
    replayed = _by_code(run_replay(counted_engine_matches(), AS_OF).updates)
    snapshot: dict[str, object] | None = None

    for match in ledger:
        update = record_live(snapshot, match)
        assert update.counted
        assert not update.late
        assert list(update.updates) == replayed[str(match.public_code)]
        snapshot = json.loads(json.dumps(update.snapshot))


@pytest.mark.parametrize("replayed_first", [1, 2, 3, 4, 5])
def test_a_live_match_after_a_replay_reports_what_the_next_replay_reports(
    replayed_first: int,
) -> None:
    # The replay's date is after every match, so each live match is dated
    # before it.
    ledger = varied_ledger()
    matches = {match.match_id: match for match in counted_engine_matches()}
    everything = _by_code(run_replay(list(matches.values()), AS_OF).updates)
    first = run_replay(
        [matches[str(match.public_code)] for match in ledger[:replayed_first]], AS_OF
    )
    snapshot = json.loads(json.dumps(first.snapshot))

    for match in ledger[replayed_first:]:
        update = record_live(snapshot, match)
        assert list(update.updates) == everything[str(match.public_code)]
        snapshot = json.loads(json.dumps(update.snapshot))


def test_a_match_already_recorded_or_refused_reports_nothing() -> None:
    match = varied_ledger()[0]
    recorded = record_live(None, match)
    refused, _ = saved_match(
        match_format=MatchFormat.SINGLES,
        divisions=MENS_SINGLES,
        confirm=[(Team.A, 0)],
    )

    assert record_live(recorded.snapshot, match).updates == ()
    assert record_live(None, refused).updates == ()


def test_a_chance_the_engine_cannot_give_is_none_live_too(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def cannot(*args: object, **kwargs: object) -> float:
        raise open_engine.EvaluationError("Not modeled.")

    monkeypatch.setattr(open_engine.RatingEngine, "predict_win_probability", cannot)

    update = record_live(None, varied_ledger()[2])

    assert [values.win_probability_a for values in update.updates] == [None]
