"""Match predictions for a signed-in player (#261, ADR 0146).

``predict_match`` answers "what are my team's odds?" from the stored
ratings of the players in the match, through the engine
(``engine_adapter.predict_match_win``; the backend does no rating math,
hard rule 2). A prediction can be turned back into a rating, so it only
ever uses ratings the caller can already look up, and it refuses the
whole request otherwise. Its checks come in a fixed order, so neither an
answer nor the work done before it tells a hidden player from an unknown
code:

1. A request wrong in itself (``PredictionRefused``, a 422 with fixed
   text that never repeats a code): the team sizes, a code repeated
   anywhere, and the caller's own Player missing from ``team`` (also an
   Account with no Player). Only the caller's own Player code is read.
2. All the players in one query. An unknown code, or a player
   ``PlayerPrivacy.shown_to_signed_in`` refuses the caller (an inactive
   or deleted Account), is ``PredictionNotFound``, the same 404 as a
   malformed code. No rating is read before this passes.
3. The ratings in one query. A player with no rating in the format gives
   an answer with no percent, and no engine is built.
4. A rating stored under another engine version, config version, or
   parameter fingerprint than the loaded one (between an upgrade and the
   recompute) is ``PredictionUnavailable``, a 503.
5. Otherwise the engine's probability, as a whole percent from 1 to 99.

No age is read, so players aged 13 to 17 are answered for like adults.
Nothing is stored or logged about who asked or about whom.

The score simulation (``apps.ratings.simulations``, #736, ADR 0160) uses the
same checks: ``check_teams``, ``shown_players``, ``stored_ratings``, and
``from_loaded_engine``.
"""

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from django.conf import settings

from apps.matches.models import OfficialRatingFormat
from apps.players.models import Player
from apps.ratings import engine_adapter
from apps.ratings.models import RatingState
from apps.ratings.schemas import (
    DEMONSTRATION_RATINGS,
    PILOT_PREDICTION_NOTE,
    PREDICTION_NOTE,
    PREDICTION_SINGLES_NOTE,
    MatchPredictionOut,
    MatchPredictionQuery,
    PredictionPlayerOut,
    rating_out,
)

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

# Fixed refusals. None names a code.
TEAM_SIZE_MESSAGE = (
    "Singles needs one player on each side, and doubles needs two on each side."
)
REPEATED_PLAYER_MESSAGE = "Each player can appear only once in the match."
NOT_ON_TEAM_MESSAGE = "Your own player must be on team."

_TEAM_SIZES = {
    OfficialRatingFormat.SINGLES.value: 1,
    OfficialRatingFormat.DOUBLES.value: 2,
}


@dataclass(frozen=True)
class PredictionRefused(Exception):
    """A request wrong in itself: the field, a field code, fixed text."""

    field: str
    code: str
    message: str


class PredictionNotFound(Exception):
    """A player is unknown or not shown to the caller. Says neither which nor why."""


class PredictionUnavailable(Exception):
    """A stored rating comes from another engine or config than the loaded one."""


def check_teams(
    viewer: "_User",
    rating_format: OfficialRatingFormat,
    team: Sequence[str],
    opponents: Sequence[str],
) -> None:
    """Refuse teams wrong in themselves (``PredictionRefused``): a team size,
    a repeated code, or the viewer's own Player not on ``team``. It reads
    only the viewer's own Player code."""
    size = _TEAM_SIZES[str(rating_format.value)]
    if len(team) != size:
        raise PredictionRefused("team", "team_size", TEAM_SIZE_MESSAGE)
    if len(opponents) != size:
        raise PredictionRefused("opponents", "team_size", TEAM_SIZE_MESSAGE)
    counts = Counter([*team, *opponents])
    repeated = {code for code, count in counts.items() if count > 1}
    if repeated:
        # On team when the repeat touches it (a code on both sides
        # included), else on opponents, where the only repeat is.
        field = "team" if repeated & set(team) else "opponents"
        raise PredictionRefused(field, "duplicate_player", REPEATED_PLAYER_MESSAGE)
    own = (
        Player.objects.filter(account_id=viewer.pk)
        .values_list("public_code", flat=True)
        .first()
    )
    if own is None or own not in team:
        raise PredictionRefused("team", "invalid", NOT_ON_TEAM_MESSAGE)


# The columns the visibility check and the answer read: never an
# encrypted Player field, so nothing personal is decrypted.
_CHECKED_COLUMNS = ("public_code", "account__is_active", "privacy__player")


def shown_players(viewer: "_User", codes: Sequence[str]) -> dict[str, Player]:
    """The players behind ``codes``, by code, in one query.

    Raises ``PredictionNotFound`` unless every one exists and is shown to
    ``viewer``. Call it before any rating is read or any engine is built.
    """
    players = {
        player.public_code: player
        for player in Player.objects.select_related("account", "privacy")
        .only(*_CHECKED_COLUMNS)
        .filter(public_code__in=codes)
    }
    if len(players) != len(codes) or not all(
        player.privacy.shown_to_signed_in(viewer) for player in players.values()
    ):
        raise PredictionNotFound
    return players


def stored_ratings(
    players: Mapping[str, Player], codes: Sequence[str], rating_format: str
) -> dict[str, RatingState | None]:
    """Each code's stored rating in the format, in the order of ``codes``, in
    one query. None for a player with no rating in it."""
    states = {
        state.player_id: state
        for state in RatingState.objects.filter(
            player__in=[players[code].pk for code in codes],
            rating_format=rating_format,
        )
    }
    return {code: states.get(players[code].pk) for code in codes}


def from_loaded_engine(states: Sequence[RatingState]) -> bool:
    """Whether every rating names the loaded engine, config, and parameters."""
    version = engine_adapter.engine_version()
    labels = engine_adapter.live_config()
    return all(
        state.engine_version == version
        and state.config_version == labels.config_version
        and state.parameter_fingerprint == labels.parameter_fingerprint
        for state in states
    )


def _win_percent(probability: float) -> int:
    """A whole percent from 1 to 99 (ADR 0146): presentation, not rating math."""
    return min(99, max(1, round(probability * 100)))


def predict_match(viewer: "_User", query: MatchPredictionQuery) -> MatchPredictionOut:
    """The prediction for ``query``, asked by ``viewer``, in the module's order.

    Raises ``PredictionRefused``, ``PredictionNotFound``, or
    ``PredictionUnavailable``. The codes in ``query`` are canonical.
    """
    check_teams(viewer, query.format, query.team, query.opponents)
    codes = [*query.team, *query.opponents]
    players = shown_players(viewer, codes)
    rating_format = str(query.format.value)
    by_code = stored_ratings(players, codes, rating_format)
    unrated = [code for code, state in by_code.items() if state is None]
    rated = [state for state in by_code.values() if state is not None]
    if not unrated and not from_loaded_engine(rated):
        raise PredictionUnavailable

    win_percent = None
    if not unrated:
        ratings = {
            code: float(state.rating)
            for code, state in by_code.items()
            if state is not None
        }
        probability = engine_adapter.predict_match_win(
            rating_format,
            [(code, ratings[code]) for code in query.team],
            [(code, ratings[code]) for code in query.opponents],
            scoring_type=str(query.scoring_type),
            game_target=int(query.game_target),
            win_by=int(query.win_by),
            best_of=int(query.best_of),
        )
        win_percent = _win_percent(probability)

    def player_out(
        code: str, side: Literal["team", "opponents"]
    ) -> PredictionPlayerOut:
        state = by_code[code]
        own = players[code].account_id == viewer.pk
        return PredictionPlayerOut(
            code=code,
            side=side,
            rating=None if state is None else rating_out(state, own=own),
        )

    note = PILOT_PREDICTION_NOTE if settings.PILOT_OPEN else PREDICTION_NOTE
    if query.format == OfficialRatingFormat.SINGLES:
        note = f"{note} {PREDICTION_SINGLES_NOTE}"
    return MatchPredictionOut(
        format=query.format,
        scoring_type=query.scoring_type,
        game_target=int(query.game_target),
        win_by=int(query.win_by),
        best_of=int(query.best_of),
        win_percent=win_percent,
        players=[
            *(player_out(code, "team") for code in query.team),
            *(player_out(code, "opponents") for code in query.opponents),
        ],
        unrated=unrated,
        provisional=any(state.provisional for state in rated),
        demonstration=DEMONSTRATION_RATINGS,
        note=note,
    )
