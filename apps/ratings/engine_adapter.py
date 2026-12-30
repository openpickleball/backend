"""The backend's one link to the rating engine (``open_engine``).

This is the only application module that imports ``open_engine``, tests
aside (a test checks it). The backend never computes a rating itself (hard
rule 2): it converts its records to the engine's types, calls the engine,
and converts the engine's results to plain data. The engine is pinned to
one PyPI version in ``pyproject.toml`` and ``uv.lock`` (see ``docs/engine.md``).

Converting a Match (``to_engine_match``):

- ``match_id`` is the Match's OPEN Code, and each player id is the
  Player's OPEN Code. A correction is a new Match with a new code.
- Team A and team B come from each participant's team, each sorted by
  code, so the output is deterministic.
- The rating format is the one stored on the Match when it was recorded
  (``Match.rating_format``, ADR 0024), never the players' current gender
  divisions, so a division removed later does not move a past match. The
  engine feeds the category matches into overall doubles itself.
- The match type is the one stored on the Match when it was recorded
  (``Match.match_type``, ADR 0035): the Event's kind at that moment,
  ``rec_verified`` for a Club with no Event, and self-reported for neither
  (decision F1 in #1, ADR 0024). A direct match (no Event, sent by an
  application with direct authority, ADR 0128, #555) keeps the label the
  application sent: ``tournament``, ``league``, or ``rec_verified``. It is
  never the Event's current kind, so a later change of the kind does not
  move a past match. Apart from a direct match's label, submitted input
  never chooses it.
- The game format is the stored scoring type, game target, win-by, and
  score cap (#564)
  (``validate_match``'s rules). Games are ordered by game number.
- ``played_at`` keeps its instant, in a ``datetime.timezone`` of the stored
  UTC offset.
- ``confirmed_by`` is exactly the Players with a ``confirm`` decision on
  the Match. No Audit Event adds confirmers (#273): the audit log is not
  read.
- The status is always completed: the backend stores only completed
  matches. The backend's own status is confirmation state, and which
  matches count is ``Match.objects.counted()``, not this conversion.

A match prediction (``predict_match_win``, #261, ADR 0146) builds an
empty engine, adds only the players in the match with their stored
ratings, and returns the engine's own win probability. It never loads the
``EngineSnapshot``.

A score simulation (``simulate_change``, #736, ADR 0160) does load it: a
change depends on each player's true rating deviation, which the engine
accepts only in its own saved state. It records the made-up match on a
copy that is thrown away, and returns one player's change, with that
player's rating before and after it.

A rating to send (``shown_rating``, #863, ADR 0170) is the engine's own
function too. Call it through ``apps.ratings.shown``, which knows when it
applies.

How predictions turned out (``win_prediction_groups``, #735, ADR 0164) is
the engine's own grouping of the chances it gave, with its edges as whole
percents.

A full replay (``run_replay``) also returns what the engine reported for
each match that counted (``MatchUpdateValues``, #55), and a live update
(``record_live``) returns the same values for its match.

Every value goes through an explicit table. A value a table does not know
raises ``EngineMappingError``, whose message names the field. A table
takes only a ``str`` (or a ``str`` choice) for a text value and an
``int`` (or an ``int`` choice) for a number, never a bool or a float. The
engine refuses subclasses, so every value passed is a plain ``str``,
``int``, ``date``, ``tuple``, or ``frozenset``.
"""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import ClassVar

import open_engine
from django.conf import settings
from django.db.models import Prefetch

from apps.matches.models import (
    RATING_FORMATS_BY_FORMAT,
    BestOf,
    ConfirmationDecision,
    GameTarget,
    Match,
    MatchFormat,
    MatchParticipant,
    MatchType,
    RatingFormat,
    ScoringType,
    Team,
    WinBy,
)


class EngineMappingError(ValueError):
    """A backend value has no engine value. The message names the field."""


# The tables. Keys are the backend's stored values, as plain values.

_MATCH_FORMATS: Mapping[str, open_engine.RatingFormat] = {
    str(MatchFormat.SINGLES.value): open_engine.RatingFormat.SINGLES,
    str(MatchFormat.DOUBLES.value): open_engine.RatingFormat.DOUBLES,
}

_RATING_FORMATS: Mapping[str, open_engine.RatingFormat] = {
    str(RatingFormat.SINGLES.value): open_engine.RatingFormat.SINGLES,
    str(RatingFormat.DOUBLES.value): open_engine.RatingFormat.DOUBLES,
    str(RatingFormat.MIXED_DOUBLES.value): open_engine.RatingFormat.MIXED_DOUBLES,
    str(RatingFormat.DOUBLES_MEN.value): open_engine.RatingFormat.DOUBLES_MEN,
    str(RatingFormat.DOUBLES_WOMEN.value): open_engine.RatingFormat.DOUBLES_WOMEN,
}

_MATCH_TYPES: Mapping[str, open_engine.MatchType] = {
    str(MatchType.TOURNAMENT.value): open_engine.MatchType.TOURNAMENT,
    str(MatchType.LEAGUE.value): open_engine.MatchType.LEAGUE,
    str(MatchType.REC_VERIFIED.value): open_engine.MatchType.REC_VERIFIED,
    str(MatchType.SELF_REPORTED.value): open_engine.MatchType.SELF_REPORTED,
}

# The other way, for the match a reliability path assumes.
_MATCH_TYPE_VALUES: Mapping[open_engine.MatchType, str] = {
    engine_value: value for value, engine_value in _MATCH_TYPES.items()
}

_SCORING_TYPES: Mapping[str, open_engine.ScoringType] = {
    str(ScoringType.SIDE_OUT.value): open_engine.ScoringType.SIDE_OUT,
    str(ScoringType.RALLY.value): open_engine.ScoringType.RALLY,
}

_GAME_TARGETS: Mapping[int, int] = {
    int(GameTarget.ELEVEN.value): 11,
    int(GameTarget.FIFTEEN.value): 15,
    int(GameTarget.TWENTY_ONE.value): 21,
}

_BEST_OF: Mapping[int, int] = {
    int(BestOf.ONE.value): 1,
    int(BestOf.THREE.value): 3,
    int(BestOf.FIVE.value): 5,
}

_TEAMS: Mapping[str, Team] = {str(team.value): team for team in Team}

_WIN_BY: Mapping[int, int] = {
    int(WinBy.ONE.value): 1,
    int(WinBy.TWO.value): 2,
}

_CONFIRM = str(ConfirmationDecision.CONFIRM.value)


def _look_up[V](table: Mapping[str, V], value: object, what: str, code: str) -> V:
    """The table's value for a text ``value``, or EngineMappingError naming ``what``."""
    if isinstance(value, str) and value in table:
        return table[value]
    raise EngineMappingError(f"Match {code}: the {what} {value!r} has no engine value.")


def _look_up_number(
    table: Mapping[int, int], value: object, what: str, code: str
) -> int:
    """The table's value for a whole-number ``value``; never a bool or a float."""
    if isinstance(value, int) and not isinstance(value, bool) and value in table:
        return table[value]
    raise EngineMappingError(f"Match {code}: the {what} {value!r} has no engine value.")


def _score_cap(value: object, target: object, code: str) -> int | None:
    """The stored score cap as the engine's ``cap``: None, or a whole
    number above the game target (#564)."""
    if value is None:
        return None
    if (
        isinstance(value, int)
        and not isinstance(value, bool)
        and isinstance(target, int)
        and value > target
    ):
        return int(value)
    raise EngineMappingError(f"Match {code}: the score cap {value!r} is not valid.")


def engine_version() -> str:
    """Return the version of the installed engine."""
    return open_engine.__version__


def shown_rating(rating: float) -> float:
    """The rating to show for a real one, never below 2.0 (#863, ADR 0170).

    The engine's function, which compresses a rating below 2.5 and gives a
    higher one back as it is. Only ``apps.ratings.shown`` calls it.
    """
    return float(open_engine.shown_rating(float(rating)))


def load_config() -> open_engine.Config:
    """The engine config: the published parameter set the settings name.

    Raises ``open_engine.ConfigError`` for a label the installed engine
    does not publish.
    """
    return open_engine.Config.published(settings.OPEN_ENGINE_PARAMETER_SET)


def replay_interval_days() -> int:
    """The engine's published replay schedule, in days (#52, ADR 0060).

    ``Config.replay_interval_days`` of the loaded config: how often the
    engine expects a scheduled replay, which is when it measures an
    inactive player's reliability again. The backend only decides when to
    replay from it; it computes no rating value.
    """
    return load_config().replay_interval_days


def _rating_format(match: Match, code: str) -> open_engine.RatingFormat:
    """The stored rating format, checked against the format."""
    _look_up(_MATCH_FORMATS, match.format, "format", code)
    rating_format = _look_up(
        _RATING_FORMATS, match.rating_format, "rating format", code
    )
    if match.rating_format not in RATING_FORMATS_BY_FORMAT[match.format]:
        raise EngineMappingError(
            f"Match {code}: the rating format does not fit the format."
        )
    return rating_format


def _played_at(match: Match, code: str) -> datetime | None:
    played_at, offset = match.played_at, match.played_at_utc_offset
    if played_at is None and offset is None:
        return None
    if played_at is None or offset is None:
        raise EngineMappingError(
            f"Match {code}: played_at and its UTC offset must both be set or both empty."
        )
    if played_at.tzinfo is None or played_at.utcoffset() is None:
        raise EngineMappingError(f"Match {code}: played_at has no time zone.")
    if type(offset) is not int:
        raise EngineMappingError(
            f"Match {code}: the played_at offset is not a whole number."
        )
    zone = timezone(timedelta(minutes=offset))
    local = played_at.astimezone(zone)
    # The engine takes exactly a datetime, never a subclass.
    return datetime(
        local.year,
        local.month,
        local.day,
        local.hour,
        local.minute,
        local.second,
        local.microsecond,
        tzinfo=zone,
    )


def to_engine_match(match: Match) -> open_engine.Match:
    """Convert a saved backend Match to an ``open_engine.Match``.

    Reads the Match's participants and their Players, games, and
    confirmations, through any prefetched rows (see
    ``counted_engine_matches``). It does not choose which matches count:
    pass only ``Match.objects.counted()`` rows. Raises
    ``EngineMappingError`` for a value with no engine value, and for a
    Match that is not saved.
    """
    if match._state.adding or match.pk is None:
        raise EngineMappingError("Only a saved Match can be converted.")
    code = str(match.public_code)
    rating_format = _rating_format(match, code)

    teams: dict[Team, list[str]] = {team: [] for team in Team}
    codes_by_player: dict[int, str] = {}
    for participant in match.participants.all():
        team = _look_up(_TEAMS, participant.team, "team", code)
        player_code = str(participant.player.public_code)
        teams[team].append(player_code)
        codes_by_player[participant.player_id] = player_code

    # Stored when the match was recorded, never the Event's current kind
    # (ADR 0035).
    match_type = _look_up(_MATCH_TYPES, match.match_type, "match type", code)

    game_format = open_engine.GameFormat(
        scoring=_look_up(_SCORING_TYPES, match.scoring_type, "scoring type", code),
        points_to=_look_up_number(
            _GAME_TARGETS, match.game_target, "game target", code
        ),
        win_by=_look_up_number(_WIN_BY, match.win_by, "win-by", code),
        cap=_score_cap(match.score_cap, match.game_target, code),
    )
    games = tuple(
        (int(game.team_a_score), int(game.team_b_score))
        for game in sorted(match.games.all(), key=lambda game: game.game_number)
    )

    confirmed_by: set[str] = set()
    for confirmation in match.confirmations.all():
        if confirmation.decision != _CONFIRM:
            continue
        try:
            confirmed_by.add(codes_by_player[confirmation.player_id])
        except KeyError:
            raise EngineMappingError(
                f"Match {code}: confirmed by a player who did not play in it."
            ) from None

    played_on = match.played_on
    return open_engine.Match(
        match_id=code,
        team_a=tuple(sorted(teams[Team.A])),
        team_b=tuple(sorted(teams[Team.B])),
        games=games,
        played_on=date(played_on.year, played_on.month, played_on.day),
        rating_format=rating_format,
        match_type=match_type,
        best_of=_look_up_number(_BEST_OF, match.best_of, "best of", code),
        game_format=game_format,
        played_at=_played_at(match, code),
        sequence=int(match.sequence),
        confirmed_by=frozenset(confirmed_by),
        status=open_engine.MatchStatus.COMPLETED,
    )


def in_order_of_play(matches: Iterable[Match]) -> list[Match]:
    """``matches`` in the order the engine plays them (``ledger_order``).

    Each is converted by ``to_engine_match``, whose rules apply, so prefetch
    its participants with their Players, games, and confirmations. It reads
    only ``public_code`` of a Player.
    """
    return sorted(
        matches, key=lambda match: open_engine.ledger_order(to_engine_match(match))
    )


def counted_engine_matches() -> list[open_engine.Match]:
    """Every match that counts (``Match.objects.counted()``), converted.

    Four queries whatever the number of matches: the matches, the
    participants with their Players, the games, and the confirmations.
    Ordered by date played, then by row, for a stable list; the engine
    orders its ledger itself.
    """
    matches = (
        Match.objects.counted()
        .prefetch_related(
            Prefetch(
                "participants",
                queryset=MatchParticipant.objects.select_related("player"),
            ),
            "games",
            "confirmations",
        )
        .order_by("played_on", "pk")
    )
    return [to_engine_match(match) for match in matches]


# Results as plain data.


@dataclass(frozen=True)
class RatingUpdate:
    """What the engine did with one match in one rating format, as plain data.

    The fields are ``open_engine.MatchResult``'s, with each enum as its
    ``str`` value. ``parent`` is the overall doubles update for a category
    match. ``possible_duplicate_of`` names another report: never show it to
    the submitter.
    """

    counted: bool
    rating_format: str
    reason: str | None
    expected_a: float
    actual_a: float
    surprise: float
    effective_weight: float
    deltas: dict[str, float]
    frozen: tuple[str, ...]
    clamped: tuple[str, ...]
    imbalance: float
    late: bool
    parent: "RatingUpdate | None"
    possible_duplicate_of: str | None


@dataclass(frozen=True)
class ReplayProvenance:
    """One replay's provenance, as plain data (hard rule 4).

    The fields are ``open_engine.ReplayInfo``'s, with
    ``net_rating_created`` keyed by each rating format's ``str`` value,
    plus the installed engine's version.
    """

    as_of: date
    config_version: str
    config_fingerprint: str
    params_version: str | None
    parameter_fingerprint: str
    matches_considered: int
    matches_counted: int
    net_rating_created: dict[str, float]
    engine_version: str


@dataclass(frozen=True)
class AssumedMatch:
    """The match every count in a ``ReliabilityPath`` assumes, as plain data.

    The fields are ``open_engine.AssumedMatch``'s, with the match type as
    the backend's stored value and ``points_to`` under the backend's name,
    ``game_target``. ``played_on`` is the reference date.
    """

    match_type: str
    best_of: int
    games_played: int
    game_target: int
    effective_weight: float
    played_on: date


@dataclass(frozen=True)
class ReliabilityPath:
    """What would raise a rating's reliability to the target, as plain data.

    The fields are ``open_engine.ReliabilityPath``'s that the backend
    stores (issue #567, ADR 0163). The counts are the engine's estimates,
    never computed or adjusted here (hard rule 2); None is a count over the
    engine's limit of 1,000 matches, or a target it cannot reach. ``contacts_for_full_variety`` is not stored, so it
    is left out.
    """

    target: float
    verified_matches_needed: int
    matches_needed_new_contacts: int | None
    matches_needed_same_contacts: int | None
    connectivity_capped: bool
    assumed_match: AssumedMatch


@dataclass(frozen=True)
class RatingSummary:
    """A player's rating in one format, as plain data (#45).

    The fields are ``open_engine.PlayerSummary``'s that the backend stores,
    with the rating format as its ``str`` value and every date a plain
    ``date``. The values are the engine's own, never rounded or computed
    here (hard rule 2). ``imported_reliability`` and the seed provenance
    fields (``initial_*``) are left out because OPEN takes no external
    rating (hard rule 5, ADR 0150). ``account_linked`` and ``connectivity``
    are not stored, so they are left out too. ``reliability_path`` is what
    would raise ``reliability``, measured at the same reference date, without
    the engine's ``contacts_for_full_variety``.
    """

    player_id: str
    rating_format: str
    rating: float
    rd: float
    reliability: float
    established: bool
    matches_played: int
    last_played: date | None
    calculated_as_of: date | None
    live_updates_since_recalculation: int
    config_version: str
    params_version: str | None
    parameter_fingerprint: str
    reliability_path: ReliabilityPath | None


@dataclass(frozen=True)
class PlayerMatchValues:
    """What one match did to one player in one rating format, as plain data.

    The fields are ``open_engine.PlayerUpdate``'s. ``frozen`` is left out:
    it is about an imported rating, which OPEN never takes (hard rule 5).
    """

    rating_before: float
    rating_after: float
    delta: float
    reliability_after: float


@dataclass(frozen=True)
class MatchUpdateValues:
    """What the engine reported for one match in one rating format (#55).

    The fields are ``open_engine.MatchUpdate``'s, with the players keyed by
    OPEN Code, team A's first. ``expected_a`` and ``actual_a`` are team A's
    shares of the points. ``win_probability_a`` is None when the engine
    cannot give one.
    """

    match_code: str
    rating_format: str
    expected_a: float
    actual_a: float
    win_probability_a: float | None
    players: dict[str, PlayerMatchValues]


def _plain_date(value: date) -> date:
    return date(value.year, value.month, value.day)


def _plain_optional_date(value: date | None) -> date | None:
    return None if value is None else _plain_date(value)


def rating_update(result: open_engine.MatchResult) -> RatingUpdate:
    """Convert an engine ``MatchResult`` to a ``RatingUpdate``."""
    return RatingUpdate(
        counted=bool(result.counted),
        rating_format=str(result.rating_format.value),
        reason=None if result.reason is None else str(result.reason.value),
        expected_a=float(result.expected_a),
        actual_a=float(result.actual_a),
        surprise=float(result.surprise),
        effective_weight=float(result.effective_weight),
        deltas={str(player): float(delta) for player, delta in result.deltas.items()},
        frozen=tuple(str(player) for player in result.frozen),
        clamped=tuple(str(player) for player in result.clamped),
        imbalance=float(result.imbalance),
        late=bool(result.late),
        parent=None if result.parent is None else rating_update(result.parent),
        possible_duplicate_of=(
            None
            if result.possible_duplicate_of is None
            else str(result.possible_duplicate_of)
        ),
    )


def _plain_optional_int(value: int | None) -> int | None:
    return None if value is None else int(value)


def reliability_path(path: open_engine.ReliabilityPath) -> ReliabilityPath:
    """Convert an engine ``ReliabilityPath`` to a ``ReliabilityPath``.

    Raises ``EngineMappingError`` for a match type the backend does not know.
    """
    assumed = path.assumed_match
    match_type = _MATCH_TYPE_VALUES.get(assumed.match_type)
    if match_type is None:
        raise EngineMappingError(
            f"Reliability path: the match type {assumed.match_type!r} has no "
            "backend value."
        )
    return ReliabilityPath(
        target=float(path.target),
        verified_matches_needed=int(path.verified_matches_needed),
        matches_needed_new_contacts=_plain_optional_int(
            path.matches_needed_new_contacts
        ),
        matches_needed_same_contacts=_plain_optional_int(
            path.matches_needed_same_contacts
        ),
        connectivity_capped=bool(path.connectivity_capped),
        assumed_match=AssumedMatch(
            match_type=match_type,
            best_of=int(assumed.best_of),
            games_played=int(assumed.games_played),
            game_target=int(assumed.points_to),
            effective_weight=float(assumed.effective_weight),
            played_on=_plain_date(assumed.played_on),
        ),
    )


def rating_summary(
    summary: open_engine.PlayerSummary, path: open_engine.ReliabilityPath
) -> RatingSummary:
    """Convert an engine ``PlayerSummary`` to a ``RatingSummary``.

    ``path`` is the engine's reliability path for the same player, format,
    and reference date.
    """
    return RatingSummary(
        player_id=str(summary.player_id),
        rating_format=str(summary.rating_format.value),
        rating=float(summary.rating),
        rd=float(summary.rd),
        reliability=float(summary.reliability),
        established=bool(summary.established),
        matches_played=int(summary.matches_played),
        last_played=_plain_optional_date(summary.last_played),
        calculated_as_of=_plain_optional_date(summary.calculated_as_of),
        live_updates_since_recalculation=int(summary.live_updates_since_recalculation),
        config_version=str(summary.config_version),
        params_version=(
            None if summary.params_version is None else str(summary.params_version)
        ),
        parameter_fingerprint=str(summary.parameter_fingerprint),
        reliability_path=reliability_path(path),
    )


def _current_summary(
    engine: open_engine.RatingEngine,
    player_id: str,
    rating_format: open_engine.RatingFormat,
    as_of: date | None = None,
) -> RatingSummary:
    """The player's summary and reliability path, at one reference date.

    Both engine calls take the same arguments, so the path always explains
    the reliability beside it. It never passes a target: the path is to the
    engine's own established threshold.
    """
    return rating_summary(
        engine.player_summary(player_id, rating_format, as_of=as_of),
        engine.reliability_path(player_id, rating_format, as_of=as_of),
    )


def replay_provenance(info: open_engine.ReplayInfo) -> ReplayProvenance:
    """Convert an engine ``ReplayInfo`` to a ``ReplayProvenance``."""
    return ReplayProvenance(
        as_of=_plain_date(info.as_of),
        config_version=str(info.config_version),
        config_fingerprint=str(info.config_fingerprint),
        params_version=None
        if info.params_version is None
        else str(info.params_version),
        parameter_fingerprint=str(info.parameter_fingerprint),
        matches_considered=int(info.matches_considered),
        matches_counted=int(info.matches_counted),
        net_rating_created={
            str(rating_format.value): float(value)
            for rating_format, value in info.net_rating_created.items()
        },
        engine_version=engine_version(),
    )


def match_update_values(update: open_engine.MatchUpdate) -> MatchUpdateValues:
    """Convert an engine ``MatchUpdate`` to a ``MatchUpdateValues``."""
    return MatchUpdateValues(
        match_code=str(update.match_id),
        rating_format=str(update.rating_format.value),
        expected_a=float(update.expected_a),
        actual_a=float(update.actual_a),
        win_probability_a=(
            None
            if update.win_probability_a is None
            else float(update.win_probability_a)
        ),
        players={
            str(player.player_id): PlayerMatchValues(
                rating_before=float(player.rating_before),
                rating_after=float(player.rating_after),
                delta=float(player.delta),
                reliability_after=float(player.reliability_after),
            )
            for player in (*update.team_a, *update.team_b)
        },
    )


# Live updates (#46, ADR 0027).


@dataclass(frozen=True)
class LiveConfig:
    """The loaded config's labels, as plain data.

    ``parameter_fingerprint`` keys the stored engine snapshot.
    """

    parameter_fingerprint: str
    config_fingerprint: str
    config_version: str
    params_version: str | None


@dataclass(frozen=True)
class LiveUpdate:
    """What recording one Match live did, as plain data.

    ``summaries`` holds each player's summary and the engine's delta, for
    every format whose update counted: the Match's own format, plus overall
    doubles for a category doubles match whose parent update counted.
    Ordered by format, then player code. ``late`` is True when the engine
    found the match (or its overall doubles update) earlier than a
    player's last match. ``snapshot`` is the engine's ``to_snapshot()``
    after recording; save it only when the update counted and was not
    late. ``already_recorded`` is True when the snapshot had the Match
    already (a redelivery): nothing was recorded. ``updates`` holds what a
    replay would report for the match (``MatchUpdateValues``), in the same
    formats as ``summaries``: its own, then overall doubles.
    """

    counted: bool
    reason: str | None
    late: bool
    already_recorded: bool
    summaries: tuple[tuple[RatingSummary, float], ...]
    updates: tuple[MatchUpdateValues, ...]
    snapshot: dict[str, object]
    parameter_fingerprint: str
    config_fingerprint: str
    config_version: str
    params_version: str | None


def _live_config(cfg: open_engine.Config) -> LiveConfig:
    return LiveConfig(
        parameter_fingerprint=str(cfg.parameter_fingerprint()),
        config_fingerprint=str(cfg.fingerprint()),
        config_version=str(cfg.version),
        params_version=None if cfg.params_version is None else str(cfg.params_version),
    )


def live_config() -> LiveConfig:
    """The labels of the config ``load_config()`` loads."""
    return _live_config(load_config())


def _summaries(
    engine: open_engine.RatingEngine, result: open_engine.MatchResult
) -> tuple[tuple[RatingSummary, float], ...]:
    """Each counted format's summaries, with the engine's delta for each player."""
    updates = [result]
    if result.parent is not None and result.parent.counted:
        updates.append(result.parent)
    found: list[tuple[RatingSummary, float]] = []
    for update in updates:
        rating_format = update.rating_format
        for player_id, delta in update.deltas.items():
            last_played = engine.state(player_id, rating_format).last_played
            # The engine's own default reference (the later of the last
            # replay and the player's last match), passed explicitly since
            # player_summary refuses no as_of before any replay.
            dates = [d for d in (engine.calculated_as_of, last_played) if d is not None]
            summary = _current_summary(engine, player_id, rating_format, max(dates))
            found.append((summary, float(delta)))
    found.sort(key=lambda item: (item[0].rating_format, item[0].player_id))
    return tuple(found)


@dataclass(frozen=True)
class _Before:
    """What the engine held for a live match before it was recorded."""

    ratings: dict[str, float]
    win_probability_a: float | None


def _before(
    engine: open_engine.RatingEngine, match: open_engine.Match
) -> dict[open_engine.RatingFormat, _Before]:
    """Each player's rating and team A's chance to win, before ``match``.

    In the match's own format and its parent, the formats it can update.
    A player the engine has no record of starts at the config's default
    rating, as the engine starts them.
    """
    found: dict[open_engine.RatingFormat, _Before] = {}
    for rating_format in (match.rating_format, match.rating_format.parent):
        if rating_format is None:
            continue
        ratings: dict[str, float] = {}
        for player_id in (*match.team_a, *match.team_b):
            try:
                summary = engine.player_summary(
                    player_id, rating_format, as_of=match.played_on
                )
            except open_engine.UnknownPlayerError:
                ratings[player_id] = float(engine.cfg.default_rating)
            else:
                ratings[player_id] = float(summary.rating)
        try:
            chance = float(
                engine.predict_win_probability(
                    match.team_a,
                    match.team_b,
                    rating_format,
                    match.game_format,
                    match.best_of,
                )
            )
        except open_engine.EvaluationError:
            chance = None
        found[rating_format] = _Before(ratings=ratings, win_probability_a=chance)
    return found


def _live_match_updates(
    engine: open_engine.RatingEngine,
    match: open_engine.Match,
    result: open_engine.MatchResult,
    before: Mapping[open_engine.RatingFormat, _Before],
) -> tuple[MatchUpdateValues, ...]:
    """What ``replay_with_updates`` would report for ``match``, just recorded.

    The engine reports updates only from a replay, so this reads the same
    values through its public reads: ``before`` from before the match, and
    each player's summary now, both at the date played. A test compares
    them with a replay's.
    """
    found: list[MatchUpdateValues] = []
    for update in (result, result.parent):
        if update is None or not update.counted:
            continue
        held = before[update.rating_format]
        players: dict[str, PlayerMatchValues] = {}
        for player_id in (*match.team_a, *match.team_b):
            after = engine.player_summary(
                player_id, update.rating_format, as_of=match.played_on
            )
            players[str(player_id)] = PlayerMatchValues(
                rating_before=held.ratings[player_id],
                rating_after=float(after.rating),
                delta=float(update.deltas[player_id]),
                reliability_after=float(after.reliability),
            )
        found.append(
            MatchUpdateValues(
                match_code=str(match.match_id),
                rating_format=str(update.rating_format.value),
                expected_a=float(update.expected_a),
                actual_a=float(update.actual_a),
                win_probability_a=held.win_probability_a,
                players=players,
            )
        )
    return tuple(found)


def snapshot_holds_match(snapshot: Mapping[str, object] | None, match: Match) -> bool:
    """True when the engine ``snapshot`` holds has already processed ``match``.

    Looks for the Match's OPEN Code in the engine's processed match ids.
    False for an empty snapshot, and False, not an error, when the
    snapshot cannot be loaded under the loaded config (another config or
    snapshot schema): such a snapshot holds nothing a live update can use.
    """
    if not snapshot:
        return False
    try:
        engine = open_engine.RatingEngine.from_snapshot(snapshot, load_config())
    except (open_engine.SnapshotError, open_engine.ConfigError):
        return False
    return str(match.public_code) in engine.processed_match_ids


def snapshot_considered_match_ids(
    snapshot: Mapping[str, object] | None,
) -> frozenset[str]:
    """The Match OPEN Codes the engine ``snapshot`` has considered.

    Its processed and reserved match ids (the engine's ``to_snapshot()``
    keys ``processed_match_ids`` and ``reserved_match_ids``), strings only.
    Empty for an empty snapshot; a key whose value is not a list counts as
    no ids. It does not load the snapshot into the engine, so it reads any
    stored row without raising.
    """
    if not snapshot:
        return frozenset()
    ids: set[str] = set()
    for key in ("processed_match_ids", "reserved_match_ids"):
        value = snapshot.get(key)
        if isinstance(value, list):
            ids.update(item for item in value if isinstance(item, str))
    return frozenset(ids)


def record_live(snapshot: Mapping[str, object] | None, match: Match) -> LiveUpdate:
    """Record ``match`` live on the engine ``snapshot`` holds, and return the result.

    ``snapshot`` is an earlier ``to_snapshot()`` output under the loaded
    config, or None for an empty engine. Pass only a Match that counts
    (``Match.objects.counted()``). The match is recorded without
    ``as_of``, so the engine labels it a live update. Raises
    ``EngineMappingError`` for a Match with no engine value, and the
    engine's own errors for a snapshot it refuses (``SnapshotError``,
    ``ConfigError``).
    """
    cfg = load_config()
    labels = _live_config(cfg)
    engine = (
        open_engine.RatingEngine(cfg)
        if snapshot is None
        else open_engine.RatingEngine.from_snapshot(snapshot, cfg)
    )
    engine_match = to_engine_match(match)
    if engine_match.match_id in engine.processed_match_ids:
        return LiveUpdate(
            counted=True,
            reason=None,
            late=False,
            already_recorded=True,
            summaries=(),
            updates=(),
            snapshot=dict(snapshot) if snapshot is not None else engine.to_snapshot(),
            **vars(labels),
        )
    before = _before(engine, engine_match)
    result = engine.record(engine_match)
    counted = bool(result.counted)
    late = bool(result.late) or (result.parent is not None and bool(result.parent.late))
    return LiveUpdate(
        counted=counted,
        reason=None if result.reason is None else str(result.reason.value),
        late=late,
        already_recorded=False,
        summaries=_summaries(engine, result) if counted else (),
        updates=(
            _live_match_updates(engine, engine_match, result, before) if counted else ()
        ),
        snapshot=engine.to_snapshot(),
        **vars(labels),
    )


# Full replays (#47).


@dataclass(frozen=True)
class ReplayRun:
    """What one full replay of the ledger produced, as plain data.

    ``provenance`` is the replay's (hard rule 4). ``summaries`` holds a
    summary for every player and format the replayed engine holds a state
    in, ordered by format, then player code. ``updates`` holds what the
    engine reported for each match that counted, in the ledger's order of
    play, a category match's own format before its overall doubles (#55).
    ``snapshot`` is the engine's
    ``to_snapshot()`` taken right after the replay, so it can be resumed
    from. The labels are the loaded config's.
    """

    provenance: ReplayProvenance
    summaries: tuple[RatingSummary, ...]
    updates: tuple[MatchUpdateValues, ...]
    snapshot: dict[str, object]
    parameter_fingerprint: str
    config_fingerprint: str
    config_version: str
    params_version: str | None


def run_replay(matches: list[open_engine.Match], as_of: date) -> ReplayRun:
    """Replay ``matches`` through the engine as of ``as_of`` and return the result.

    Pass every match that counts (``counted_engine_matches()``): the
    engine rebuilds every rating from them, and skips a row dated after
    ``as_of``. The snapshot is taken first, before any summary is read,
    so it is exactly what the replay produced. The players and formats
    come from the engine's public ``players`` and each player's
    ``ratings``. Each summary takes the engine's default reference date
    (no ``as_of``), which after a replay is the replay date or the
    player's last match, whichever is later. Raises the engine's own
    errors.
    """
    cfg = load_config()
    labels = _live_config(cfg)
    replayed = open_engine.replay_with_updates(
        matches, cfg=cfg, as_of=_plain_date(as_of)
    )
    engine = replayed.engine
    snapshot = engine.to_snapshot()
    info = engine.replay_info
    if info is None:  # pragma: no cover (replay always sets it)
        raise RuntimeError("The engine returned no replay provenance.")
    summaries = sorted(
        (
            _current_summary(engine, player_id, rating_format)
            for player_id, player in engine.players.items()
            for rating_format in player.ratings
        ),
        key=lambda summary: (summary.rating_format, summary.player_id),
    )
    return ReplayRun(
        provenance=replay_provenance(info),
        summaries=tuple(summaries),
        updates=tuple(match_update_values(update) for update in replayed.updates),
        snapshot=snapshot,
        **vars(labels),
    )


# Match predictions (#261, ADR 0146).

_PREDICTION = "prediction"


def _seeded_player(
    code: str, rating: float, rating_format: open_engine.RatingFormat, rd: float
) -> open_engine.Player:
    """A provisional seed holding only ``rating``, as the engine's seed rules
    allow: the new player rating deviation, every other field its default."""
    return open_engine.Player(
        id=str(code),
        ratings={rating_format: open_engine.RatingState(rating=float(rating), rd=rd)},
    )


def _uncapped_game_format(
    scoring_type: str, game_target: int, win_by: int, what: str
) -> open_engine.GameFormat:
    """The engine's game format, with no score cap. ``what`` names the match
    in an ``EngineMappingError``."""
    return open_engine.GameFormat(
        scoring=_look_up(_SCORING_TYPES, scoring_type, "scoring type", what),
        points_to=_look_up_number(_GAME_TARGETS, game_target, "game target", what),
        win_by=_look_up_number(_WIN_BY, win_by, "win by", what),
    )


def predict_match_win(
    rating_format: str,
    team: Sequence[tuple[str, float]],
    opponents: Sequence[tuple[str, float]],
    *,
    scoring_type: str,
    game_target: int,
    win_by: int,
    best_of: int,
) -> float:
    """The engine's probability that ``team`` wins a match against ``opponents``.

    Each side is ``(OPEN Code, stored rating)`` pairs. The engine is a new,
    empty one holding only these players, each a provisional seed with the
    stored rating: the engine's prediction reads only the ratings, so this
    answers as an engine that replayed the ledger would for the same
    ratings (a test checks it). The ``EngineSnapshot`` is never loaded.
    Every value goes through the tables above, and one a table does not
    know raises ``EngineMappingError``. The engine's own errors propagate.
    """
    engine_format = _look_up(
        _RATING_FORMATS, rating_format, "rating format", _PREDICTION
    )
    game_format = _uncapped_game_format(scoring_type, game_target, win_by, _PREDICTION)
    matches = _look_up_number(_BEST_OF, best_of, "best of", _PREDICTION)
    cfg = load_config()
    engine = open_engine.RatingEngine(cfg)
    rd = float(cfg.new_player_rd)
    for code, rating in (*team, *opponents):
        engine.add_player(_seeded_player(code, rating, engine_format, rd))
    return float(
        engine.predict_win_probability(
            tuple(str(code) for code, _ in team),
            tuple(str(code) for code, _ in opponents),
            engine_format,
            game_format,
            matches,
        )
    )


# Score simulations (#736, ADR 0160).

# The made-up match's id. An OPEN Code never looks like it.
_SIMULATION = "simulation"


class SimulationStateError(Exception):
    """The saved engine state cannot answer a simulation. Fixed text."""

    message: ClassVar[str] = "The saved engine state cannot answer a simulation."

    def __init__(self) -> None:
        super().__init__(self.message)


@dataclass(frozen=True)
class SimulatedChange:
    """One player's change for a made-up match, as the engine gives it.

    ``change`` is None when the match would not count, and ``reason`` is then
    the engine's own reason. ``rating_before`` and ``rating_after`` are the
    same player's real ratings around it, None then too: the change to send
    is worked out from them (``apps.ratings.shown``, ADR 0170).
    """

    change: float | None
    reason: str | None
    rating_before: float | None = None
    rating_after: float | None = None


def _stored_rating(
    cfg: open_engine.Config,
    code: str,
    rating: float,
    rating_format: open_engine.RatingFormat,
    as_of: date,
) -> float:
    """An engine state's ``rating`` as a summary gives it, and so as stored.

    The state holds more decimals than a summary. The summary is taken from a
    new engine with this player alone, because one from an engine that holds
    everybody first measures how the whole format is connected.
    """
    alone = open_engine.RatingEngine(cfg)
    alone.add_player(
        _seeded_player(code, rating, rating_format, float(cfg.new_player_rd))
    )
    return float(alone.player_summary(code, rating_format, as_of=as_of).rating)


def simulate_change(
    snapshot: Mapping[str, object],
    rating_format: str,
    *,
    player: str,
    team: Sequence[str],
    opponents: Sequence[str],
    games: Sequence[tuple[int, int]],
    match_type: str,
    scoring_type: str,
    game_target: int,
    win_by: int,
    best_of: int,
    today: date,
) -> SimulatedChange:
    """What a finished score would do to ``player``'s rating in ``rating_format``.

    ``snapshot`` is a stored ``to_snapshot()`` output. The engine loads it
    into a new engine, which shares nothing with it, and records the match
    there, live and confirmed by everyone. ``games`` gives ``team``'s points
    first. The match is dated ``today``, or the date of the players' latest
    match in the format when that is later. That date can show when someone
    else last played, so it is never returned, nor is anyone else's change or
    rating.

    Raises ``SimulationStateError`` for a snapshot the engine refuses, and
    when a player has no stored state in the format: the engine would
    otherwise use a new player's. A value the tables above do not know
    raises ``EngineMappingError``.
    """
    engine_format = _look_up(
        _MATCH_FORMATS, rating_format, "rating format", _SIMULATION
    )
    engine_type = _look_up(_MATCH_TYPES, match_type, "match type", _SIMULATION)
    game_format = _uncapped_game_format(scoring_type, game_target, win_by, _SIMULATION)
    games_in_match = _look_up_number(_BEST_OF, best_of, "best of", _SIMULATION)
    cfg = load_config()
    try:
        engine = open_engine.RatingEngine.from_snapshot(snapshot, cfg)
    except (open_engine.SnapshotError, open_engine.ConfigError):
        # The engine's text can repeat a value from the snapshot.
        raise SimulationStateError from None

    codes = [str(code) for code in (*team, *opponents)]
    played_on = _plain_date(today)
    for code in codes:
        held = engine.players.get(code)
        state = None if held is None else held.ratings.get(engine_format)
        if state is None:
            raise SimulationStateError
        if state.last_played is not None:
            played_on = max(played_on, state.last_played)

    own = str(player)
    before = engine.state(own, engine_format).rating
    result = engine.record(
        open_engine.Match(
            match_id=_SIMULATION,
            # Sorted, as ``to_engine_match`` gives a real match's teams.
            team_a=tuple(sorted(str(code) for code in team)),
            team_b=tuple(sorted(str(code) for code in opponents)),
            games=tuple((int(ours), int(theirs)) for ours, theirs in games),
            played_on=played_on,
            rating_format=engine_format,
            match_type=engine_type,
            best_of=games_in_match,
            game_format=game_format,
            confirmed_by=frozenset(codes),
            status=open_engine.MatchStatus.COMPLETED,
        )
    )
    if not result.counted:
        return SimulatedChange(
            change=None,
            reason=None if result.reason is None else str(result.reason.value),
        )
    after = engine.state(own, engine_format).rating
    return SimulatedChange(
        change=float(result.deltas[own]),
        reason=None,
        rating_before=_stored_rating(cfg, own, before, engine_format, played_on),
        rating_after=_stored_rating(cfg, own, after, engine_format, played_on),
    )


# How predictions turned out (#735, ADR 0164).


@dataclass(frozen=True)
class WinPredictionGroup:
    """The predictions in one tenth of the chance to win, as plain data.

    ``chance_from`` and ``chance_to`` are whole percents. ``mean_predicted``
    is the engine's own mean, from 0 to 1 and not rounded. ``wins`` is how
    many of the ``matches`` predictions came true.
    """

    chance_from: int
    chance_to: int
    mean_predicted: float
    matches: int
    wins: int


def win_prediction_groups(
    predictions: Iterable[tuple[float, bool]],
) -> tuple[WinPredictionGroup, ...]:
    """The engine's groups of ``(chance, won)`` predictions, lowest first.

    Pass one for each match: a team's chance to win, and whether that team
    won. The engine does the grouping and the means (hard rule 2), and a
    group with no prediction is left out. Its edges are tenths and its win
    rate is wins over count, so rounding gives back the whole percents and
    the exact wins. The engine's own errors propagate.
    """
    return tuple(
        WinPredictionGroup(
            chance_from=round(group.lower * 100),
            chance_to=round(group.upper * 100),
            mean_predicted=float(group.mean_predicted),
            matches=int(group.count),
            wins=round(group.win_rate * group.count),
        )
        for group in open_engine.group_win_predictions(predictions)
    )
