"""Score simulations for a signed-in player (#736, ADR 0160).

``simulate_score`` answers "if my match ends with this score, what happens
to my rating?" from the stored ``EngineSnapshot``, through the engine
(``engine_adapter.simulate_change``; the backend does no rating math, hard
rule 2). The change, the scores, and the public engine rules would let
someone work out a hidden player's rating, so the checks come in a fixed
order, the match prediction's (``apps.ratings.predictions``), and no answer
or work tells a hidden player from an unknown code:

1. A request wrong in itself: the teams (``PredictionRefused``), then the
   score, by the rules for a recorded match (``MatchValidationError`` from
   ``validate_match``). Only the caller's own Player code is read.
2. All the players in one query. An unknown code, or a player not shown to
   the caller, is ``PredictionNotFound``. No rating or engine state is read
   before this passes.
3. The ratings in one query. A player with no rating in the format gives an
   answer with no change, and no engine state is read.
4. A rating from another engine or config than the loaded one, or a saved
   state that is missing or cannot answer, is ``SimulationUnavailable``.

Loading the saved state takes time and memory that grow with OPEN, so only
one simulation runs at a time across every web process, held by an advisory
lock. Another request meanwhile is ``SimulationUnavailable`` at once: it
never waits, since a waiting request would hold a web worker.

The change sent is that of the caller's ratings as they are shown
(``apps.ratings.shown``, #863, ADR 0170), by the loaded parameter set.

Only the caller's own change is returned. Nothing is stored or logged, and
the snapshot row is read without a row lock.
"""

import hashlib
from typing import TYPE_CHECKING, Final, Literal, cast

from django.db import transaction
from django.utils import timezone

from apps.matches.models import MatchType, OfficialRatingFormat
from apps.matches.services import try_advisory_lock, validate_match
from apps.ratings import engine_adapter
from apps.ratings.engine_adapter import SimulatedChange, SimulationStateError
from apps.ratings.models import EngineSnapshot
from apps.ratings.predictions import (
    check_teams,
    from_loaded_engine,
    shown_players,
    stored_ratings,
)
from apps.ratings.schemas import (
    DEMONSTRATION_RATINGS,
    SIMULATION_LOWERING_WIN,
    SIMULATION_LOWERING_WIN_LITTLE,
    SIMULATION_NOT_COUNTED,
    SIMULATION_NOTE,
    SIMULATION_REPEAT_LIMIT,
    SIMULATION_SELF_REPORTED_NOTE,
    SIMULATION_SINGLES_NOTE,
    RatingSimulationOut,
    RatingSimulationQuery,
    SimulatedGameOut,
)
from apps.ratings.shown import shown_change

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

# One fixed key: one simulation at a time, whoever asks.
SIMULATION_LOCK_KEY: Final = int.from_bytes(
    hashlib.sha256(b"open:ratings:score-simulation").digest()[:8],
    "big",
    signed=True,
)

# The engine's reason for a self-reported match over its repeat limit.
_REPEAT_LIMIT = "self_reported_repeat_limit"

Outcome = Literal["estimated", "unrated", "repeat_limit", "not_counted"]


class SimulationUnavailable(Exception):
    """No answer right now: the ratings or the saved engine state do not fit
    the loaded engine, or another simulation is running."""


def _simulated(
    query: RatingSimulationQuery, games: tuple[tuple[int, int], ...], own_code: str
) -> SimulatedChange:
    """The engine's answer from the stored snapshot, one request at a time."""
    fingerprint = engine_adapter.live_config().parameter_fingerprint
    # The advisory lock is held until this transaction ends.
    with transaction.atomic():
        if not try_advisory_lock(SIMULATION_LOCK_KEY):
            raise SimulationUnavailable
        # Unique by fingerprint. Only this column, and no row lock, so a live
        # update never waits for a simulation.
        snapshot = (
            EngineSnapshot.objects.filter(parameter_fingerprint=fingerprint)
            .values_list("snapshot", flat=True)
            .first()
        )
        if not snapshot:
            raise SimulationUnavailable
        try:
            return engine_adapter.simulate_change(
                snapshot,
                str(query.format.value),
                player=own_code,
                team=query.team,
                opponents=query.opponents,
                games=games,
                match_type=str(query.match_type.value),
                scoring_type=str(query.scoring_type),
                game_target=int(query.game_target),
                win_by=int(query.win_by),
                best_of=int(query.best_of),
                today=timezone.now().date(),
            )
        except SimulationStateError:
            raise SimulationUnavailable from None


def _outcome(
    simulated: SimulatedChange,
    change: float | None,
    games: tuple[tuple[int, int], ...],
) -> tuple[Outcome, str | None]:
    """What to call the engine's answer, and the plain words for it. The real
    change says whether the rating goes down, and ``change``, the one sent,
    whether anyone can see it."""
    if simulated.change is None:
        if simulated.reason == _REPEAT_LIMIT:
            return "repeat_limit", SIMULATION_REPEAT_LIMIT
        return "not_counted", SIMULATION_NOT_COUNTED
    games_won = sum(ours > theirs for ours, theirs in games)
    won = games_won > len(games) - games_won
    if won and simulated.change < 0:
        if change == 0:
            return "estimated", SIMULATION_LOWERING_WIN_LITTLE
        return "estimated", SIMULATION_LOWERING_WIN
    return "estimated", None


def _note(query: RatingSimulationQuery) -> str:
    parts = [SIMULATION_NOTE]
    if query.match_type == MatchType.SELF_REPORTED:
        parts.append(SIMULATION_SELF_REPORTED_NOTE)
    if query.format == OfficialRatingFormat.SINGLES:
        parts.append(SIMULATION_SINGLES_NOTE)
    return " ".join(parts)


def simulate_score(
    viewer: "_User", query: RatingSimulationQuery
) -> RatingSimulationOut:
    """What the score in ``query`` would do to ``viewer``'s own rating, in the
    module's order.

    Raises ``PredictionRefused``, ``MatchValidationError``,
    ``PredictionNotFound``, or ``SimulationUnavailable``. The codes in
    ``query`` are canonical.
    """
    check_teams(viewer, query.format, query.team, query.opponents)
    games = validate_match(
        format=str(query.format.value),
        team_a=query.team,
        team_b=query.opponents,
        # One that is not two scores is refused by its place in the list.
        games=cast(list[tuple[int, int]], query.scores()),
        played_on=timezone.now().date(),
        best_of=int(query.best_of),
        game_target=int(query.game_target),
        scoring_type=str(query.scoring_type),
        win_by=int(query.win_by),
    ).games

    codes = [*query.team, *query.opponents]
    players = shown_players(viewer, codes)
    ratings = stored_ratings(players, codes, str(query.format.value))
    unrated = [code for code, state in ratings.items() if state is None]
    rated = [state for state in ratings.values() if state is not None]

    change: float | None = None
    outcome: Outcome = "unrated"
    explanation: str | None = None
    if not unrated:
        if not from_loaded_engine(rated):
            raise SimulationUnavailable
        # ``check_teams`` found the viewer's own Player on the team.
        own_code = next(
            code for code in query.team if players[code].account_id == viewer.pk
        )
        simulated = _simulated(query, games, own_code)
        if simulated.rating_after is not None:
            change = shown_change(
                simulated.rating_before,
                simulated.rating_after,
                delta=simulated.change,
                params_version=engine_adapter.live_config().params_version,
            )
        outcome, explanation = _outcome(simulated, change, games)

    return RatingSimulationOut(
        format=query.format,
        match_type=query.match_type,
        scoring_type=query.scoring_type,
        game_target=int(query.game_target),
        win_by=int(query.win_by),
        best_of=int(query.best_of),
        games=[SimulatedGameOut(team=ours, opponents=theirs) for ours, theirs in games],
        outcome=outcome,
        change=change,
        explanation=explanation,
        unrated=unrated,
        provisional=any(state.provisional for state in rated),
        demonstration=DEMONSTRATION_RATINGS,
        note=_note(query),
    )
