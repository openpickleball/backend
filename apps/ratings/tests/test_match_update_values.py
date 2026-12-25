"""What the engine reports for each match, as plain data (#55, ADR 0162).

``run_replay`` returns one ``MatchUpdateValues`` for each update
``open_engine.replay_with_updates`` reports, with the engine's values
unchanged. ``record_live`` returns the same values for one live match, so
a ledger recorded live in order and the same ledger replayed agree
exactly. Made-up data only.
"""

import json
from datetime import date, timedelta

import open_engine
import pytest

from apps.clubs.tests.factories import verified_organizer
from apps.events.models import EventKind
from apps.events.tests.factories import EventFactory
from apps.matches.models import Match, MatchFormat, RatingFormat, Team
from apps.players.models import GenderDivision
from apps.ratings.engine_adapter import (
    MatchUpdateValues,
    PlayerMatchValues,
    counted_engine_matches,
    load_config,
    rating_summary,
    record_live,
    run_replay,
)
from apps.ratings.tests.builders import MIXED, saved_match

pytestmark = pytest.mark.django_db

START = date(2026, 3, 1)
AS_OF = date(2026, 4, 30)
MENS_SINGLES = {Team.A: (GenderDivision.MENS,), Team.B: (GenderDivision.MENS,)}


def _ledger() -> list[Match]:
    """Six matches in order of play: new players, first matches in a doubles
    category with and without an overall doubles rating, a singles rematch,
    and two self-reported ones."""
    event = EventFactory.create(
        kind=EventKind.TOURNAMENT, organizer=verified_organizer()
    )
    mixed, four = saved_match(event=event, divisions=MIXED, played_on=START)
    man_a, woman_a = four[Team.A]
    woman_b, man_b = four[Team.B]
    open_doubles, _ = saved_match(
        event=event,
        players=four,
        rating_format=RatingFormat.DOUBLES,
        played_on=START + timedelta(days=1),
        games=((3, 11), (11, 9), (2, 11)),
    )
    singles, two = saved_match(
        event=event,
        match_format=MatchFormat.SINGLES,
        divisions=MENS_SINGLES,
        played_on=START + timedelta(days=2),
    )
    newcomer, other = two[Team.A][0], two[Team.B][0]
    # Two players with an overall doubles rating, two with none.
    mens, _ = saved_match(
        event=event,
        players={Team.A: [newcomer, other], Team.B: [man_a, man_b]},
        played_on=START + timedelta(days=9),
    )
    assert mens.rating_format == RatingFormat.DOUBLES_MEN
    rematch, _ = saved_match(
        match_format=MatchFormat.SINGLES,
        players={Team.A: [other], Team.B: [newcomer]},
        confirm=[(Team.A, 0), (Team.B, 0)],
        played_on=START + timedelta(days=20),
    )
    again, _ = saved_match(
        players={Team.A: [woman_a, man_a], Team.B: [man_b, woman_b]},
        confirm=[(Team.A, 0), (Team.B, 0)],
        played_on=START + timedelta(days=21),
        games=((11, 0), (11, 0)),
    )
    return [mixed, open_doubles, singles, mens, rematch, again]


def _by_code(
    updates: tuple[MatchUpdateValues, ...],
) -> dict[str, list[MatchUpdateValues]]:
    found: dict[str, list[MatchUpdateValues]] = {}
    for update in updates:
        found.setdefault(update.match_code, []).append(update)
    return found


def test_a_replay_run_holds_every_update_the_engine_reports() -> None:
    _ledger()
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
    _ledger()
    matches = counted_engine_matches()

    run = run_replay(matches, AS_OF)

    engine = open_engine.replay(matches, cfg=load_config(), as_of=AS_OF)
    assert run.snapshot == engine.to_snapshot()
    assert {(s.player_id, s.rating_format): s for s in run.summaries} == {
        (player_id, str(rating_format.value)): rating_summary(
            engine.player_summary(player_id, rating_format)
        )
        for player_id, player in engine.players.items()
        for rating_format in player.ratings
    }


def test_matches_recorded_live_report_what_a_replay_reports() -> None:
    ledger = _ledger()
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
    ledger = _ledger()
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
    match = _ledger()[0]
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

    update = record_live(None, _ledger()[2])

    assert [values.win_probability_a for values in update.updates] == [None]
