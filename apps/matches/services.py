"""Score validation and recording: how a match submission enters the ledger.

Every path that submits a Match (the results API, CSV upload, organizer
tools, partner imports) calls ``record_match``, which calls
``validate_match`` before it writes anything, so an impossible score never
reaches the ledger (CLAUDE.md, hard rule 3). ``validate_match`` takes plain
values and does no database access.

Before anything else, ``record_match`` checks that the submitter may
submit the match (``apps.matches.permissions``) and raises
``MatchPermissionDenied`` if not. A refused submitter gets no validation
detail and no duplicate error, so it cannot learn whether a match exists.
Next it checks that a Submission Batch it was given fits the submission
(``BATCH_REFUSED``), so a bulk void of that batch reaches only matches its
submitter sent. A submission with a batch never confirms a pending exact
duplicate (ADR 0036).

After that check, ``record_match`` refuses a Player whose Account is
inactive, reads the Event's stored start and end dates by id, and runs
``validate_match`` (which refuses a date played outside them,
``outside_event_dates``, #207, ADR 0052, and a new match played more
than ``MATCH_MAX_AGE_DAYS`` days before today in UTC, ``too_old``, #594,
ADR 0133) and every model rule on the
Match, its participants, and its games. The Event's dates are read by
id after the permission checks, with the batch and inactive player reads,
before validation, so nothing invalid reaches a lock, a duplicate lookup,
or a write. ``edit_match`` drafts its correction the same way, so a
correction outside the stored Event's dates is refused too. It then detects duplicates (a security-sensitive area,
CLAUDE.md hard rule 8). In one transaction, under advisory locks, it:

- refuses an external id the same Partner Application already used, for a
  Match in any status (``DuplicateKind.DUPLICATE_EXTERNAL_ID``);
- asks ``apps.matches.repeats`` whether the match repeats an earlier one
  (#712, ADR 0148): a Match that is not voided, with the same two teams in
  either order and the same date played. With equal scores (equal
  fingerprints) it is refused (``DuplicateKind.DUPLICATE_MATCH``), and with
  other scores it is saved and flagged with one ``MatchFlag`` per earlier
  Match, unless its sender said that they are two matches: two external
  ids, two match numbers or one results file, or a player's
  ``separate_from``.

A refusal raises ``DuplicateMatchError``. It names the earlier Match's
OPEN code only when the submitter may know it: the same Account or
Partner Application submitted that Match, or the submitting Account's
Player played in it. Anyone else learns only that such a match exists.
The database backs the exact rule with a partial unique constraint
on the fingerprint and ``repeat`` (how many such matches came before), and
the external id rule with its own constraint. A concurrent insert that
trips either still raises ``DuplicateMatchError``. ``sequence`` is not part
of the fingerprint.

Last, for a new match with an Event (a trusted submitter's, which counts
at once, or, during its Organizer's trial, once its players confirm it,
ADR 0064), and for a new direct match (no Event, from an application with
direct authority, ADR 0128, #555, which follows the application's trial
the same way, #557, and out of it still waits for its players when it
repeats a result that rests on them, ``repeats_unsettled``, #558), it takes the submitter's advisory
lock and writes one
signal-only ``unusual_submission`` flag per unusual submission rule that
fires (``apps.matches.unusual``, #206, ADR 0049). Such a flag holds
nothing, changes no rating, and sends no signal or notice. A
self-submission, an edit's correction, and a submission that confirms a
pending exact duplicate are never flagged this way.

The rest of this docstring describes ``validate_match``.

Players are any hashable reference, since each path resolves players its
own way, but each player must be given as exactly one canonical reference:
a resolved Player, or an OPEN Code already passed through
``apps.public_ids.codes.normalize()``. Never pass raw input. Every
reference in one call must be the same kind (the same type): a call that
mixes kinds is refused with ``mixed_player_references``. The duplicate and
both-teams checks compare references by equality, so two spellings of one
code, or a Player and its code, would count as two players. Teams and the game list are lists or
tuples; anything else (a string, a generator, a dict) is an issue.

Defaults: a missing game target means 11, a missing scoring type means
side-out, a missing win-by means 2, and a missing score cap means none
(#564). A missing best-of is inferred by ``infer_best_of``: the smallest
allowed best-of whose winning number of games the last game reaches, with
no game after it. Scoring type changes no rule: a game is won at the
target by the win-by margin or more, or past the target by exactly the
margin, or at the score cap by 1 up to the margin. These are exactly the
rules of the engine's ``GameFormat.validate_game``; a game to win by 1
may go past the target, such as 12-11 to 11 (owner decision on #564).

A failure raises one ``MatchValidationError`` with every issue found. Each
issue has a field, a code, and a message, the shape of the API's
``FieldError``. Messages are fixed text, game numbers, and allowed values,
never a submitted value (CLAUDE.md, API).

No rule reads payment status or any paid entitlement: the function takes
no such input (CLAUDE.md, hard rule 7).
"""

import dataclasses
import hashlib
import json
from collections.abc import Callable, Collection, Hashable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from enum import StrEnum
from typing import TYPE_CHECKING, Any, TypeGuard

from django.contrib.auth import get_user_model
from django.core.exceptions import NON_FIELD_ERRORS, ValidationError
from django.db import IntegrityError, connection, transaction
from django.db.models import CharField, Exists, Model, OuterRef, Q, QuerySet
from django.db.models.functions import Cast
from django.utils import timezone
from oauth2_provider.models import get_application_model

from apps.accounts.locks import hold_active_account
from apps.audit.models import AuditAction, AuditEvent
from apps.audit.services import record_event, snapshot
from apps.clubs.models import Club, Organizer
from apps.clubs.visibility import hold_shown_club
from apps.events.models import Event
from apps.matches.counting import (
    day_before,
    linked,
    send_day_changes,
)
from apps.matches.models import (
    DIRECT_MATCH_TYPES,
    MAX_GAMES,
    MAX_UTC_OFFSET_MINUTES,
    BestOf,
    ConfirmationDecision,
    FlagReason,
    Game,
    GameTarget,
    Match,
    MatchConfirmation,
    MatchFlag,
    MatchFormat,
    MatchParticipant,
    MatchStatus,
    MatchType,
    RatingFormat,
    ScoringType,
    SubmissionBatch,
    Team,
    WinBy,
    source_match_type,
)
from apps.matches.notices import (
    schedule_recorded_notice,
    schedule_trial_notice,
)
from apps.matches.permissions import (
    DIRECT_DUPLICATE_RULE,
    Actor,
    MatchPermissionDenied,
    MatchSubmission,
    check_can_create_match,
    dispute_settled,
    has_direct_authority,
    in_direct_trial,
    settled_own_dispute,
)
from apps.matches.repeats import (
    Claim,
    DayLedger,
    FileRow,
    RepeatHint,
    RepeatPlan,
    exact_matches,
    live_matches,
    plan_repeat,
    restated_flags,
)
from apps.matches.signals import match_confirmed
from apps.matches.unusual import (
    flag_unusual_submission as flag_unusual_submission,  # Patched by tests.
)
from apps.partners.models import ClubApplicationGrant
from apps.players.models import GenderDivision, Player

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

    from apps.partners.models import PartnerApplication

PLAYERS_PER_TEAM: dict[MatchFormat, int] = {
    MatchFormat.SINGLES: 1,
    MatchFormat.DOUBLES: 2,
}

_MENS = str(GenderDivision.MENS.value)
_WOMENS = str(GenderDivision.WOMENS.value)
# An empty division is one a removal cleared (#190, #116).
_KNOWN_DIVISIONS = frozenset({_MENS, _WOMENS, ""})
_UNKNOWN_DIVISION = "A player's gender division is not a known division."
_UNKNOWN_FORMAT = "The match format is not singles or doubles."
_REFUSED_PLAN = "A match that the plan refused is never written."
_NOT_REFUSED = "The plan refuses no match."

BATCH_REFUSED = "This submission batch does not fit this match."
MATCH_TYPE_REQUIRED = "A match with no Event needs a match type."
MATCH_TYPE_REFUSED = "This match type is not allowed for this match."
MATCH_TYPE_WITH_EVENT = "A match with an Event takes its match type from the Event."
_OUTSIDE_EVENT_DATES = "The date played must fall within the event's dates."
# A match is refused when it was played more than this many days before it
# reached OPEN (#594, ADR 0133). A rule of the standard, not a setting.
MATCH_MAX_AGE_DAYS = 30
_TOO_OLD = (
    f"A match must be sent to OPEN within {MATCH_MAX_AGE_DAYS} days of the "
    "date it was played."
)


def derive_rating_format(
    format: str, team_a: Sequence[str], team_b: Sequence[str]
) -> RatingFormat:
    """The rating format of a match, from its format and its players' divisions.

    ``team_a`` and ``team_b`` hold each player's gender division. Singles is
    ``singles``. In doubles, four men's players are ``doubles_men``, four
    women's players ``doubles_women``, one of each on each team
    ``mixed_doubles``, and any other mix, or a player with no division,
    ``doubles`` (ADR 0024). Raises ``ValueError`` for an unknown format or
    division; the message never names a division (ADR 0009).
    """
    divisions = [*team_a, *team_b]
    if any(division not in _KNOWN_DIVISIONS for division in divisions):
        raise ValueError(_UNKNOWN_DIVISION)
    if format == MatchFormat.SINGLES:
        return RatingFormat.SINGLES
    if format != MatchFormat.DOUBLES:
        raise ValueError(_UNKNOWN_FORMAT)
    if divisions and all(division == _MENS for division in divisions):
        return RatingFormat.DOUBLES_MEN
    if divisions and all(division == _WOMENS for division in divisions):
        return RatingFormat.DOUBLES_WOMEN
    if all(sorted(team) == [_MENS, _WOMENS] for team in (team_a, team_b)):
        return RatingFormat.MIXED_DOUBLES
    return RatingFormat.DOUBLES


def _stored_rating_format(
    format: str,
    keys_a: Sequence[int],
    keys_b: Sequence[int],
    divisions: Mapping[int, str] | None = None,
) -> RatingFormat:
    """The rating format from the players' divisions as stored now, in one
    query, or from ``divisions``, the ones the caller has just read.

    A player whose row is gone gets the format's base value here, so the
    model rules that run next (``_clean_all``) report the missing player
    as a ``MatchValidationError``, as they would without this lookup.
    """
    stored = (
        divisions
        if divisions is not None
        else dict(
            Player.objects.filter(pk__in=[*keys_a, *keys_b]).values_list(
                "pk", "gender_division"
            )
        )
    )
    if any(key not in stored for key in (*keys_a, *keys_b)):
        return RatingFormat(format)
    return derive_rating_format(
        format, [stored[key] for key in keys_a], [stored[key] for key in keys_b]
    )


def _stored_match_type(event: "Event | None", club: "Club | None") -> str:
    """The match type to store, from the Event's kind as stored now.

    ``rec_verified`` for a Club with no Event and ``self_reported`` for
    neither (ADR 0024, ADR 0035). The kind is read from the database by
    id, never from the instance. An Event whose row is gone (or an unsaved
    one) gets the instance's kind here, so the model rules that run next
    (``_clean_all``) report the missing Event as a ``MatchValidationError``.
    """
    from_source = source_match_type(
        has_event=event is not None, has_club=club is not None
    )
    if event is None:
        assert from_source is not None  # noqa: S101 - for mypy: source_match_type has one for no Event
        return str(from_source)
    stored = None
    if event.pk is not None:
        stored = (
            type(event)
            ._base_manager.filter(pk=event.pk)
            .values_list("kind", flat=True)
            .first()
        )
    return str(event.kind if stored is None else stored)


@dataclass(frozen=True)
class MatchIssue:
    """One problem with a submission.

    From ``validate_match``, ``field`` is ``format``, ``team_a``,
    ``team_b``, ``games``, ``games.<i>`` (0-based), ``played_on``,
    ``best_of``, ``game_target``, ``scoring_type``, ``win_by``, or
    ``score_cap``. ``record_match``
    also reports the model's rules: a ``Match`` field's name (such as
    ``external_id``, ``played_on``, or ``submitted_by_user``), ``match`` for
    a rule on the whole Match, ``games.<i>`` for a game's field, and
    ``team_a`` or ``team_b`` for a participant's.
    """

    field: str
    code: str
    message: str


class MatchValidationError(Exception):
    """A submission broke one or more rules. ``issues`` is never empty."""

    def __init__(self, issues: Sequence[MatchIssue]) -> None:
        super().__init__("The match is not valid.")
        self.issues: tuple[MatchIssue, ...] = tuple(issues)


@dataclass(frozen=True)
class ValidatedMatch:
    """A submission that passed, with the defaults and inference applied."""

    format: MatchFormat
    team_a: tuple[Hashable, ...]
    team_b: tuple[Hashable, ...]
    games: tuple[tuple[int, int], ...]
    played_on: date
    best_of: BestOf
    game_target: GameTarget
    scoring_type: ScoringType
    win_by: WinBy = WinBy.TWO
    score_cap: int | None = None


def _or_list(items: Sequence[object]) -> str:
    words = [str(item) for item in items]
    if len(words) <= 2:
        return " or ".join(words)
    return f"{', '.join(words[:-1])}, or {words[-1]}"


def _labels(choices: Sequence[str]) -> str:
    return _or_list([label.lower() for label in choices])


_FORMAT_CHOICE = f"Choose a format of {_labels(MatchFormat.labels)}."
_SCORING_CHOICE = f"Choose a scoring type of {_labels(ScoringType.labels)}."
_TARGET_CHOICE = f"Choose a game target of {_or_list(GameTarget.values)}."
_WIN_BY_CHOICE = f"Choose a win-by of {_or_list(WinBy.values)}."
_SCORE_CAP_INVALID = "Enter a score cap above the game target, or none."
_BEST_OF_CHOICE = f"Choose a best-of of {_or_list(BestOf.values)}."
_CANNOT_INFER = f"The games do not decide a best of {_or_list(BestOf.values)} match."


def _is_int(value: object) -> TypeGuard[int]:
    return isinstance(value, int) and not isinstance(value, bool)


def _deciding_game(winners: Sequence[Team], best_of: int) -> int | None:
    """The index of the game that decides the match, or None if none does."""
    needed = best_of // 2 + 1
    wins = {Team.A: 0, Team.B: 0}
    for index, winner in enumerate(winners):
        wins[winner] += 1
        if wins[winner] == needed:
            return index
    return None


def infer_best_of(winners: Sequence[Team]) -> BestOf | None:
    """The smallest best-of the games decide, with no game after the decision.

    ``winners`` is each game's winning team in order. Returns None when no
    allowed best-of fits.
    """
    if not winners:
        return None
    for best_of in sorted(BestOf):
        if _deciding_game(winners, best_of) == len(winners) - 1:
            return best_of
    return None


def _team_players(
    field: str, label: str, team: object
) -> tuple[MatchIssue | None, tuple[Hashable, ...] | None]:
    """A team's players, or the issue that makes them unusable.

    A team is a list or tuple. A string or bytes is refused, not read one
    player per character. Each player is hashable and not None.
    """
    if not isinstance(team, list | tuple):
        return MatchIssue(
            field, "invalid", f"Enter {label} as a list of players."
        ), None
    for player in team:
        try:
            hash(player)
        except TypeError:
            player = None
        if player is None:
            return MatchIssue(
                field, "invalid_player", f"{label} lists a player that is not valid."
            ), None
    return None, tuple(team)


def _team_issues(
    match_format: MatchFormat | None, team_a: object, team_b: object
) -> tuple[list[MatchIssue], tuple[Hashable, ...] | None, tuple[Hashable, ...] | None]:
    """Check both teams. Returns the issues and each usable team, or None."""
    issues: list[MatchIssue] = []
    teams = (("team_a", "Team A", team_a), ("team_b", "Team B", team_b))
    players: dict[str, tuple[Hashable, ...] | None] = {}
    for field, label, team in teams:
        issue, players[field] = _team_players(field, label, team)
        if issue is not None:
            issues.append(issue)
    a, b = players["team_a"], players["team_b"]
    # A Player never equals its code, so the equality checks below cannot
    # be trusted unless every reference is the same kind.
    mixed = (
        a is not None
        and b is not None
        and len({type(player) for player in (*a, *b)}) > 1
    )

    for field, label, _team in teams:
        members = players[field]
        if members is None:
            continue
        if match_format is not None:
            size = PLAYERS_PER_TEAM[match_format]
            if len(members) != size:
                noun = "player" if size == 1 else "players"
                issues.append(
                    MatchIssue(
                        field,
                        "team_size",
                        f"{label} must have {size} {noun} in "
                        f"{match_format.label.lower()}.",
                    )
                )
        if not mixed and len(set(members)) != len(members):
            issues.append(
                MatchIssue(
                    field, "duplicate_player", f"{label} lists a player more than once."
                )
            )
    if mixed:
        issues.append(
            MatchIssue(
                "team_b",
                "mixed_player_references",
                "Give every player the same kind of reference.",
            )
        )
    elif a is not None and b is not None and set(a) & set(b):
        issues.append(
            MatchIssue(
                "team_b", "player_on_both_teams", "A player cannot be on both teams."
            )
        )
    return issues, a, b


def _game_issue(
    index: int,
    game: object,
    target: GameTarget | None,
    win_by: WinBy | None = WinBy.TWO,
    cap: int | None = None,
) -> tuple[MatchIssue | None, tuple[int, int] | None]:
    """Check one game. Returns its issue, or None and its scores.

    The score rules need a valid target and win-by; with either missing
    only the shape of the scores is checked. ``cap`` is a valid cap or
    None.
    """
    field = f"games.{index}"
    number = index + 1
    if not isinstance(game, tuple | list) or len(game) != 2:
        return MatchIssue(
            field, "invalid_score", f"Game {number}: enter two scores as whole numbers."
        ), None
    a, b = game
    if not (_is_int(a) and _is_int(b)):
        return MatchIssue(
            field,
            "invalid_score",
            f"Game {number}: enter each score as a whole number.",
        ), None
    if a < 0 or b < 0:
        return MatchIssue(
            field, "negative_score", f"Game {number}: scores cannot be negative."
        ), None
    if a == b:
        return MatchIssue(field, "tie", f"Game {number} cannot end in a tie."), None
    if target is not None and win_by is not None:
        high, low = max(a, b), min(a, b)
        if high < target:
            return MatchIssue(
                field,
                "target_not_reached",
                f"Game {number}: the winner must reach the game target.",
            ), None
        if cap is not None and high > cap:
            return MatchIssue(
                field,
                "above_score_cap",
                f"Game {number}: a game ends at the score cap.",
            ), None
        if high == target:
            if high - low < win_by:
                # Only a win by 2 can fail here. The code keeps its name.
                return MatchIssue(
                    field,
                    "not_won_by_two",
                    f"Game {number}: the winner must win by {win_by} points.",
                ), None
        elif cap is not None and high == cap:
            # A game at the cap ends there, by 1 up to the margin.
            if high - low > win_by:
                return MatchIssue(
                    field,
                    "capped_score_unreachable",
                    f"Game {number}: a game that reaches the score cap ends "
                    f"there, with the loser within {win_by} points.",
                ), None
        elif high - low != win_by:
            return MatchIssue(
                field,
                "played_past_target",
                f"Game {number}: a game played past the target ends when one "
                f"team leads by {win_by}.",
            ), None
    return None, (a, b)


def latest_played_on() -> date:
    """The latest date played OPEN accepts now: the latest local date
    anywhere on Earth."""
    latest = timezone.now().astimezone(UTC) + timedelta(minutes=MAX_UTC_OFFSET_MINUTES)
    return latest.date()


def _played_on_issue(played_on: object) -> MatchIssue | None:
    if not isinstance(played_on, date) or isinstance(played_on, datetime):
        return MatchIssue("played_on", "invalid", "Enter the date played as a date.")
    if played_on > latest_played_on():
        return MatchIssue(
            "played_on", "future_date", "The date played cannot be in the future."
        )
    return None


def earliest_played_on(received_on: date) -> date:
    """The oldest date played OPEN accepts for a match it received on
    ``received_on``, a UTC day: ``MATCH_MAX_AGE_DAYS`` before it (#594)."""
    return received_on - timedelta(days=MATCH_MAX_AGE_DAYS)


def validate_match(
    *,
    format: str,
    team_a: Sequence[Hashable],
    team_b: Sequence[Hashable],
    games: Sequence[tuple[int, int]],
    played_on: date,
    best_of: int | None = None,
    game_target: int | None = None,
    scoring_type: str | None = None,
    win_by: int | None = None,
    score_cap: int | None = None,
    event_dates: tuple[date, date] | None = None,
    earliest: date | None = None,
) -> ValidatedMatch:
    """Check a submitted match against every rule and return it with defaults.

    ``event_dates`` is the start and end date of the match's Event, given
    as plain dates (the caller reads them, #207). A ``played_on`` before
    the start or after the end is refused (``outside_event_dates``, fixed
    text that names neither date), unless ``played_on`` already has its
    own issue. With no dates, no such check is made.

    ``earliest`` is the oldest date played allowed, given as a plain date
    (#594, ADR 0133). A ``played_on`` before it is refused (``too_old``,
    fixed text that names the limit and no date). With None, no such check
    is made: only a caller that applies the rule another way, or a
    correction that keeps its stored date, may pass None.

    Raises ``MatchValidationError`` with every issue found.
    """
    issues: list[MatchIssue] = []

    match_format: MatchFormat | None = None
    if format in MatchFormat.values:
        match_format = MatchFormat(format)
    else:
        issues.append(MatchIssue("format", "invalid_choice", _FORMAT_CHOICE))
    team_issues, players_a, players_b = _team_issues(match_format, team_a, team_b)
    issues.extend(team_issues)

    scoring: ScoringType | None = ScoringType.SIDE_OUT
    if scoring_type is not None:
        if isinstance(scoring_type, str) and scoring_type in ScoringType.values:
            scoring = ScoringType(scoring_type)
        else:
            scoring = None
            issues.append(MatchIssue("scoring_type", "invalid_choice", _SCORING_CHOICE))

    target: GameTarget | None = GameTarget.ELEVEN
    if game_target is not None:
        if _is_int(game_target) and game_target in GameTarget.values:
            target = GameTarget(game_target)
        else:
            target = None
            issues.append(MatchIssue("game_target", "invalid_choice", _TARGET_CHOICE))

    margin: WinBy | None = WinBy.TWO
    if win_by is not None:
        if _is_int(win_by) and win_by in WinBy.values:
            margin = WinBy(win_by)
        else:
            margin = None
            issues.append(MatchIssue("win_by", "invalid_choice", _WIN_BY_CHOICE))

    cap: int | None = None
    cap_valid = True
    if score_cap is not None:
        # Without a valid target the cap is compared with the lowest
        # target; the target's own issue already stops the match.
        floor = target if target is not None else min(GameTarget.values)
        if _is_int(score_cap) and score_cap > floor:
            cap = score_cap
        else:
            cap_valid = False
            issues.append(MatchIssue("score_cap", "invalid", _SCORE_CAP_INVALID))

    chosen_best_of: BestOf | None = None
    best_of_valid = True
    if best_of is not None:
        if _is_int(best_of) and best_of in BestOf.values:
            chosen_best_of = BestOf(best_of)
        else:
            best_of_valid = False
            issues.append(MatchIssue("best_of", "invalid_choice", _BEST_OF_CHOICE))

    scores: list[tuple[int, int]] = []
    games_valid = True
    if not isinstance(games, list | tuple):
        # A string, a generator, or a dict is not read as games.
        games_valid = False
        issues.append(
            MatchIssue("games", "invalid", "Enter the games as a list of scores.")
        )
    elif len(games) == 0:
        games_valid = False
        issues.append(MatchIssue("games", "no_games", "Enter at least one game."))
    elif len(games) > MAX_GAMES:
        # One issue, not one per game of an oversized list.
        games_valid = False
        issues.append(
            MatchIssue("games", "too_many_games", f"Enter at most {MAX_GAMES} games.")
        )
    else:
        for index, game in enumerate(games):
            issue, score = _game_issue(
                index, game, target, margin, cap if cap_valid else None
            )
            if issue is not None:
                games_valid = False
                issues.append(issue)
            elif score is not None:
                scores.append(score)
    if target is None or margin is None or not cap_valid:
        # Without a valid target, win-by, and cap the games' outcome
        # cannot be trusted.
        games_valid = False

    if games_valid and best_of_valid:
        winners = [Team.A if a > b else Team.B for a, b in scores]
        if chosen_best_of is None:
            chosen_best_of = infer_best_of(winners)
            if chosen_best_of is None:
                issues.append(MatchIssue("best_of", "cannot_infer", _CANNOT_INFER))
        else:
            deciding = _deciding_game(winners, chosen_best_of)
            if deciding is None:
                issues.append(
                    MatchIssue(
                        "games", "not_decided", "The games do not decide the match."
                    )
                )
            elif deciding < len(winners) - 1:
                after = deciding + 1
                issues.append(
                    MatchIssue(
                        f"games.{after}",
                        "game_after_decided",
                        f"Game {after + 1} was played after the match was decided.",
                    )
                )

    played_on_issue = _played_on_issue(played_on)
    if played_on_issue is not None:
        issues.append(played_on_issue)
    elif earliest is not None and played_on < earliest:
        issues.append(MatchIssue("played_on", "too_old", _TOO_OLD))
    elif event_dates is not None and not (
        event_dates[0] <= played_on <= event_dates[1]
    ):
        issues.append(
            MatchIssue("played_on", "outside_event_dates", _OUTSIDE_EVENT_DATES)
        )

    if (
        issues
        or match_format is None
        or players_a is None
        or players_b is None
        or scoring is None
        or target is None
        or margin is None
        or not cap_valid
        or chosen_best_of is None
    ):
        # Each None above always comes with an issue.
        raise MatchValidationError(issues)
    return ValidatedMatch(
        format=match_format,
        team_a=players_a,
        team_b=players_b,
        games=tuple(scores),
        played_on=played_on,
        best_of=chosen_best_of,
        game_target=target,
        scoring_type=scoring,
        win_by=margin,
        score_cap=cap,
    )


# Duplicate detection.

_FINGERPRINT_VERSION = 1


def _canonical_teams(
    team_a: Sequence[int], team_b: Sequence[int]
) -> tuple[tuple[int, ...], tuple[int, ...], bool]:
    """Each team sorted, the lower team first, and whether they were swapped."""
    first, second = tuple(sorted(team_a)), tuple(sorted(team_b))
    if first > second:
        return second, first, True
    return first, second, False


def _digest(payload: dict[str, object]) -> bytes:
    text = json.dumps(payload, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(text.encode()).digest()


def match_fingerprint(
    team_a: Sequence[int],
    team_b: Sequence[int],
    played_on: date,
    games: Sequence[Sequence[int]],
) -> str:
    """A SHA-256 hex digest of the teams, the date played, and the scores.

    Players are Player primary keys. Neither the team order (with each
    game's scores swapped to match) nor the player order within a team
    changes it. Any other change to the players, date, or scores does.
    """
    first, second, swapped = _canonical_teams(team_a, team_b)
    scores = [[b, a] if swapped else [a, b] for a, b in games]
    payload: dict[str, object] = {
        "v": _FINGERPRINT_VERSION,
        "teams": [list(first), list(second)],
        "played_on": played_on.isoformat(),
        "games": scores,
    }
    return _digest(payload).hex()


def _lock_key(payload: dict[str, object]) -> int:
    """A signed 64-bit advisory lock key for a payload."""
    return int.from_bytes(_digest(payload)[:8], "big", signed=True)


def _lineup_lock_key(
    team_a: Sequence[int], team_b: Sequence[int], played_on: date
) -> int:
    """One lock for every exact and near duplicate of a lineup on a date."""
    first, second, _swapped = _canonical_teams(team_a, team_b)
    return _lock_key(
        {
            "lock": "lineup",
            "teams": [list(first), list(second)],
            "played_on": played_on.isoformat(),
        }
    )


def _external_id_lock_key(application_id: int, external_id: str) -> int:
    """One lock for an application's external id."""
    return _lock_key(
        {"lock": "external_id", "application": application_id, "id": external_id}
    )


def submitter_lock_key(submitter: "Actor") -> int:
    """One lock for a submitter's unusual submission counts (#206).

    ``record_match()`` takes it last in its write transaction, so the
    counts of one Account's or application's concurrent submissions see
    each other. After it the call takes no new lock. Before it, the call takes only share locks (the Account, the
    Players, and the Event, ``FOR KEY SHARE``) and advisory locks, plus,
    on the duplicate path, a Match row ``FOR UPDATE`` that the lineup lock
    already covers (any other transaction touching that row holds the
    same lineup lock first). So no transaction waiting for this lock holds
    a row this one needs, and no cycle forms.
    """
    kind = "application" if isinstance(submitter, get_application_model()) else "user"
    return _lock_key({"lock": "unusual_submission", kind: submitter.pk})


_FINGERPRINT_CONSTRAINT = "matches_match_fingerprint_repeat_unique_unless_voided"
_EXTERNAL_ID_CONSTRAINT = "matches_match_external_id_unique_per_application"


class DuplicateKind(StrEnum):
    """Why a submission was refused as a duplicate."""

    DUPLICATE_MATCH = "duplicate_match"
    DUPLICATE_EXTERNAL_ID = "duplicate_external_id"


_DUPLICATE_MESSAGES: dict[DuplicateKind, str] = {
    DuplicateKind.DUPLICATE_MATCH: "This match was already submitted",
    DuplicateKind.DUPLICATE_EXTERNAL_ID: (
        "This application already submitted a match with this external ID"
    ),
}
_CODE_JOINERS: dict[DuplicateKind, str] = {
    DuplicateKind.DUPLICATE_MATCH: " as ",
    DuplicateKind.DUPLICATE_EXTERNAL_ID: ": ",
}


class DuplicateMatchError(Exception):
    """A submission repeats an earlier Match.

    ``existing_code`` is that Match's OPEN code when the submitter may know
    it (see ``_visible_code``), otherwise None. The message is fixed text
    and that code, never a submitted value.

    ``hint`` is what an Organizer can change in its results file, for the
    file's report only. ``restated`` is set when the refused submission
    answers a hold (``repeats.restated_flags``): the path that catches the
    error, or lets it through, calls ``workflow.settle_restated`` with it,
    after its own transaction rolled back (#712, ADR 0148).
    """

    def __init__(
        self,
        kind: DuplicateKind,
        existing_code: str | None,
        *,
        hint: RepeatHint | None = None,
        restated: Claim | None = None,
    ) -> None:
        self.kind = kind
        self.existing_code = existing_code
        self.hint = hint
        self.restated = restated
        super().__init__(self.message)

    @property
    def message(self) -> str:
        text = _DUPLICATE_MESSAGES[self.kind]
        if self.existing_code is None:
            return f"{text}."
        return f"{text}{_CODE_JOINERS[self.kind]}{self.existing_code}."


def _visible_code(
    existing: Match,
    submitted_by_user: "_User | None",
    submitted_by_application: "PartnerApplication | None",
    ledger: DayLedger | None = None,
) -> str | None:
    """The earlier Match's code, if the submitter may know it, else None.

    The submitter may know it when it submitted that Match (the same
    Account or Partner Application), or when the submitting Account's
    Player played in it. Anyone else learns only that such a match exists.
    A preview's ``ledger`` knows who played without another query.
    """
    if (
        submitted_by_application is not None
        and existing.submitted_by_application_id == submitted_by_application.pk
    ):
        return existing.public_code
    if submitted_by_user is not None and (
        existing.submitted_by_user_id == submitted_by_user.pk
        or (
            ledger.plays_in(submitted_by_user.pk, existing)
            if ledger is not None
            else existing.participants.filter(
                player__account=submitted_by_user
            ).exists()
        )
    ):
        return existing.public_code
    return None


def _issues_from_validation_error(error: ValidationError) -> list[MatchIssue]:
    """One ``MatchIssue`` per model validation error. Non-field errors go
    under ``match``."""
    issues: list[MatchIssue] = []
    for name, items in error.error_dict.items():
        field = "match" if name == NON_FIELD_ERRORS else name
        for item in items:
            for message in item.messages:
                issues.append(MatchIssue(field, item.code or "invalid", message))
    return issues


def _advisory_lock(key: int) -> None:
    """Hold a Postgres advisory lock until the transaction ends."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s)", [key])


def advisory_lock(key: int) -> None:
    """Wait for and hold an advisory lock until the transaction ends."""
    _advisory_lock(key)


def try_advisory_lock(key: int) -> bool:
    """Hold an advisory lock until the transaction ends, if free now.

    Returns False, without waiting, when another session holds it.
    """
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_try_advisory_xact_lock(%s)", [key])
        row = cursor.fetchone()
    return bool(row and row[0])


def _external_id_match(
    application: "PartnerApplication", external_id: str
) -> Match | None:
    """The application's Match with this external id, in any status.

    A voided Match keeps its external id, and its correction (#26) reuses
    it, so the Match that is not voided comes first, else the latest
    voided one.
    """
    matches = Match.objects.filter(
        submitted_by_application=application, external_id=external_id
    )
    live = matches.exclude(status=MatchStatus.VOIDED).first()
    if live is not None:
        return live
    return matches.order_by("-created_at", "-pk").first()


def _exact_match(fingerprint: str) -> Match | None:
    """The oldest Match that is not voided with this fingerprint, if any."""
    return next(iter(exact_matches(fingerprint)), None)


INACTIVE_PLAYER_MESSAGE = "No player has this OPEN Code."


def hold_submitting_account(account: object) -> None:
    """Lock an acting Account's row ``FOR KEY SHARE`` and check it is active.

    Call first in a write transaction that records, corrects, voids, or
    settles a Match, or confirms an application's trial match (#559).
    Raises ``MatchPermissionDenied`` (fixed text) for an Account that is
    gone or inactive under the lock. Anything that is not a saved Account
    (an application, None) is left alone.
    """
    if not isinstance(account, get_user_model()) or account.pk is None:
        return
    if not hold_active_account(account.pk):
        raise MatchPermissionDenied


def refuse_inactive_players(
    keys_a: Sequence[int],
    keys_b: Sequence[int],
    *,
    lock: bool = False,
    allowed: Collection[int] = (),
) -> None:
    """Refuse a new Match that names a Player whose Account is inactive.

    A deleted or deactivated Account's Player stays in the Ledger, but no
    new Match names it (ADR 0048). The submission paths already treat
    such a Player as unknown; this is the same rule for any other caller,
    with the same code and fixed text. With ``lock``, inside the write
    transaction, the Players are first locked ``FOR KEY SHARE`` (the lock
    the participant inserts take anyway), so a concurrent Account
    deletion, which holds the Player ``FOR UPDATE``, commits first and is
    seen. A Player whose row is gone counts as inactive. ``allowed`` are
    Players a correction keeps from the Match it corrects (``edit_match``):
    they may stay even when inactive.
    """
    keys = [*keys_a, *keys_b]
    if lock:
        table = connection.ops.quote_name(Player._meta.db_table)
        with connection.cursor() as cursor:
            cursor.execute(
                f"SELECT id FROM {table} WHERE id = ANY(%s) ORDER BY id FOR KEY SHARE",  # noqa: S608 - table name from the model, ids are a parameter
                [sorted(set(keys))],
            )
            present = {row[0] for row in cursor.fetchall()}
    else:
        present = set(keys)
    inactive = {key for key in keys if key not in present} | set(
        Player.objects.filter(pk__in=keys, account__is_active=False).values_list(
            "pk", flat=True
        )
    )
    issues = [
        MatchIssue(team, "unknown_player", INACTIVE_PLAYER_MESSAGE)
        for team, keys in (("team_a", keys_a), ("team_b", keys_b))
        if any(key in inactive and key not in allowed for key in keys)
    ]
    if issues:
        raise MatchValidationError(issues)


def direct_match_type_issues(
    *,
    event: "Event | None",
    submitted_by_application: "PartnerApplication | None",
    match_type: str | None,
) -> list[MatchIssue]:
    """The ``match_type`` rules of a submission (ADR 0128, #555).

    A match with an Event takes its type from the Event, so a type sent
    with one is ``match_type_with_event`` (decision D6). With no Event,
    an application's match is a direct match and needs one of
    ``DIRECT_MATCH_TYPES`` (``match_type_required`` when none is sent,
    ``match_type_refused`` for any other, ``self_reported`` included,
    since the engine needs player confirmations for it, ADR 0024). An
    Account never sends a type (``match_type_refused``): a match with
    neither is its self-submission, ``self_reported``. No type with an
    Event, or from an Account with no Event, is the rule from before.
    Each issue is on the ``match_type`` field, with fixed text that never
    repeats the value sent.
    """
    if event is not None:
        if match_type is None:
            return []
        return [
            MatchIssue("match_type", "match_type_with_event", MATCH_TYPE_WITH_EVENT)
        ]
    if submitted_by_application is None:
        if match_type is None:
            return []
        return [MatchIssue("match_type", "match_type_refused", MATCH_TYPE_REFUSED)]
    if match_type is None:
        return [MatchIssue("match_type", "match_type_required", MATCH_TYPE_REQUIRED)]
    if match_type not in DIRECT_MATCH_TYPES:
        return [MatchIssue("match_type", "match_type_refused", MATCH_TYPE_REFUSED)]
    return []


def _player_keys(team: object) -> list[int]:
    """Each team member's pk. A member that is not a saved Player is a
    programming error, not user input."""
    if not isinstance(team, list | tuple):
        # validate_match reports it.
        return []
    keys: list[int] = []
    for member in team:
        if not isinstance(member, Player) or member.pk is None:
            raise TypeError("record_match takes saved Players as team members.")
        keys.append(member.pk)
    return keys


def _clean_all(
    match: Match,
    participants: Sequence[MatchParticipant],
    games: Sequence[Game],
    *,
    links_read: bool = False,
) -> None:
    """Run every model's field and clean() rules, before anything is written.

    Raises one ``MatchValidationError`` with every issue. The unique
    constraints are left to the duplicate checks and the database: a
    conflict that slips past the checks becomes ``DuplicateMatchError`` on
    insert. A game's issues go under ``games.<i>`` and a participant's
    under its team's field.

    ``links_read`` says that the caller has just read the submitting
    Account, the Event, and the players (``KnownFacts``), so the queries
    that check that they exist are left out, and nothing else.
    """
    issues: list[MatchIssue] = []
    try:
        match.full_clean(
            exclude=["submitted_by_user", "event"] if links_read else None,
            validate_constraints=False,
        )
    except ValidationError as error:
        issues.extend(_issues_from_validation_error(error))
    for participant in participants:
        field = "team_a" if participant.team == Team.A else "team_b"
        try:
            participant.full_clean(
                exclude=["match", "player"] if links_read else ["match"],
                validate_constraints=False,
            )
        except ValidationError as error:
            issues.extend(
                MatchIssue(field, issue.code, issue.message)
                for issue in _issues_from_validation_error(error)
            )
    for index, game in enumerate(games):
        try:
            game.full_clean(exclude=["match"], validate_constraints=False)
        except ValidationError as error:
            issues.extend(
                MatchIssue(f"games.{index}", issue.code, issue.message)
                for issue in _issues_from_validation_error(error)
            )
    if issues:
        raise MatchValidationError(issues)


def _save_new(match: Match) -> None:
    """Insert the Match, turning a duplicate constraint into DuplicateMatchError.

    The pre-insert checks run under advisory locks, so this fires only when
    a write skipped them.
    """
    try:
        with transaction.atomic():
            match.save()
    except IntegrityError as error:
        constraint = getattr(
            getattr(error.__cause__, "diag", None), "constraint_name", None
        )
        existing: Match | None = None
        kind = DuplicateKind.DUPLICATE_MATCH
        if constraint == _EXTERNAL_ID_CONSTRAINT and match.submitted_by_application:
            kind = DuplicateKind.DUPLICATE_EXTERNAL_ID
            existing = _external_id_match(
                match.submitted_by_application, match.external_id
            )
        elif constraint == _FINGERPRINT_CONSTRAINT:
            existing = _exact_match(match.fingerprint)
        if existing is None:
            raise
        code = _visible_code(
            existing, match.submitted_by_user, match.submitted_by_application
        )
        raise DuplicateMatchError(kind, code) from None


@dataclass(frozen=True)
class RecordedMatch:
    """What ``record_match`` did.

    ``created`` is True for a new Match, and False when the submission
    confirmed an existing pending Match it exactly duplicates (see
    ``record_match``).
    """

    match: Match
    created: bool


@dataclass(frozen=True)
class MatchDraft:
    """A validated, cleaned Match with its participants and games, not saved.

    Built by ``draft_match`` and written by ``insert_draft``, the creation
    core that ``record_match`` and the workflow's ``edit_match`` share.
    """

    match: Match
    participants: tuple[MatchParticipant, ...]
    games: tuple[Game, ...]
    keys_a: tuple[int, ...]
    keys_b: tuple[int, ...]


@dataclass(frozen=True)
class KnownFacts:
    """What ``draft_match`` would read for each match of one Event, read
    once by the results file preview (#760) for all its rows.

    Only for a caller that has just read the Event, the submitting Account,
    and every player, in the same transaction.
    """

    # The Event's start and end date and its kind, as stored.
    event_dates: tuple[date, date]
    event_kind: str
    # Each player's gender division, by row id.
    divisions: Mapping[int, str]


def _event_dates(event: "Event | None") -> tuple[date, date] | None:
    """The stored start and end dates of ``event``, read by id.

    None for no Event, an unsaved one, or one not stored; the permission
    check under ``hold_event`` refuses a missing Event.
    """
    if event is None or event.pk is None:
        return None
    return (
        Event.objects.filter(pk=event.pk).values_list("start_date", "end_date").first()
    )


def draft_match(
    *,
    format: str,
    team_a: Sequence[Player],
    team_b: Sequence[Player],
    games: Sequence[tuple[int, int]],
    played_on: date,
    best_of: int | None = None,
    game_target: int | None = None,
    scoring_type: str | None = None,
    win_by: int | None = None,
    score_cap: int | None = None,
    submitted_by_user: "_User | None" = None,
    submitted_by_application: "PartnerApplication | None" = None,
    external_id: str = "",
    event: "Event | None" = None,
    club: "Club | None" = None,
    played_at: datetime | None = None,
    played_at_utc_offset: int | None = None,
    location: str = "",
    event_label: str = "",
    bracket_label: str = "",
    sequence: int = 0,
    submission_batch: SubmissionBatch | None = None,
    match_type: str | None = None,
    match_number: int | None = None,
    earliest: date | None,
    known: KnownFacts | None = None,
) -> MatchDraft:
    """Validate a match and run every model rule, with no lock or write.

    Raises ``MatchValidationError`` for a score or model rule. Checks no
    permission and does not check ``submission_batch``: each caller checks
    its own first (``record_match`` calls ``check_batch``). Call it only
    after the permission check: it reads the Event's stored dates by id
    (``_event_dates``) and gives them to ``validate_match``, so a played
    date outside them is refused (#207, ADR 0052). They are not read again
    under ``hold_event``'s lock, so a date change committed in between (in
    the admin or, while no match names the Event, the organizer Event
    API) is missed (accepted).

    ``earliest`` is the oldest date played allowed (#594, ADR 0133). It
    has no default, so every path that drafts a match says which rule it
    applies: ``check_match_submission`` the rule for a new match, and the
    workflow the rule for a correction. None checks no age.

    ``match_type`` is a direct match's label (ADR 0128, #555), or the
    stored type of the match with no Event that an edit corrects; it is
    used only with no Event. Otherwise the type comes from the Event or
    the Club (``_stored_match_type``). The caller checks the label first
    (``direct_match_type_issues``).

    ``known`` holds the stored facts the caller has read already, for a
    match with an Event. Only the results file preview passes it (#760),
    since it records nothing: a path that writes reads them again.
    """
    keys_a = _player_keys(team_a)
    keys_b = _player_keys(team_b)
    validated = validate_match(
        format=format,
        team_a=team_a,
        team_b=team_b,
        games=games,
        played_on=played_on,
        best_of=best_of,
        game_target=game_target,
        scoring_type=scoring_type,
        win_by=win_by,
        score_cap=score_cap,
        event_dates=_event_dates(event) if known is None else known.event_dates,
        earliest=earliest,
    )
    fingerprint = match_fingerprint(
        keys_a, keys_b, validated.played_on, validated.games
    )
    if known is not None:
        match_type = known.event_kind
    elif match_type is None or event is not None:
        match_type = _stored_match_type(event, club)
    match = Match(
        format=validated.format,
        rating_format=_stored_rating_format(
            validated.format,
            keys_a,
            keys_b,
            None if known is None else known.divisions,
        ),
        match_type=match_type,
        played_on=validated.played_on,
        best_of=validated.best_of,
        game_target=validated.game_target,
        scoring_type=validated.scoring_type,
        win_by=validated.win_by,
        score_cap=validated.score_cap,
        submitted_by_user=submitted_by_user,
        submitted_by_application=submitted_by_application,
        external_id=external_id,
        event=event,
        club=club,
        played_at=played_at,
        played_at_utc_offset=played_at_utc_offset,
        location=location,
        event_label=event_label,
        bracket_label=bracket_label,
        sequence=sequence,
        fingerprint=fingerprint,
        submission_batch=submission_batch,
        match_number=match_number,
    )
    participants = [
        MatchParticipant(match=match, player_id=key, team=team)
        for team, keys in ((Team.A, keys_a), (Team.B, keys_b))
        for key in keys
    ]
    game_rows = [
        Game(match=match, game_number=number, team_a_score=a, team_b_score=b)
        for number, (a, b) in enumerate(validated.games, start=1)
    ]
    # Every model rule runs before any lock, duplicate lookup, or write. Among other
    # things this strips external_id, so the lookups use the stored form.
    _clean_all(match, participants, game_rows, links_read=known is not None)
    return MatchDraft(
        match=match,
        participants=tuple(participants),
        games=tuple(game_rows),
        keys_a=tuple(keys_a),
        keys_b=tuple(keys_b),
    )


def keep_rating_format(draft: MatchDraft, corrects: Match) -> None:
    """Give a correction with the same teams its match's rating format (#318).

    When the draft has the same format and the same two teams, in either
    order, as ``corrects`` (the saved match it corrects), the draft takes
    that match's stored rating format. Otherwise the draft keeps the format
    ``draft_match`` derived from the players' divisions as stored now. So a
    division removed after the match was recorded (#190, Account deletion,
    ADR 0048) never moves a correction that kept its teams to another
    format. Everything is read from the database by id; a ledger row's
    teams and rating format never change.
    """
    format, rating_format = (
        Match.objects.filter(pk=corrects.pk)
        .values_list("format", "rating_format")
        .get()
    )
    teams: dict[str, set[int]] = {}
    for player_id, team in MatchParticipant.objects.filter(
        match_id=corrects.pk
    ).values_list("player_id", "team"):
        teams.setdefault(team, set()).add(player_id)
    stored = {frozenset(players) for players in teams.values()}
    wanted = {frozenset(draft.keys_a), frozenset(draft.keys_b)}
    # The same format, so the kept value fits the check constraint that
    # ties it to the format, as it did on the stored row.
    if format == draft.match.format and len(wanted) == 2 and wanted == stored:
        draft.match.rating_format = rating_format


def stored_lineup_lock_key(match: Match) -> int:
    """The lineup lock key of a saved match, from its stored players and date."""
    played_on = Match.objects.filter(pk=match.pk).values_list("played_on", flat=True)
    teams: dict[str, list[int]] = {Team.A: [], Team.B: []}
    for player_id, team in MatchParticipant.objects.filter(
        match_id=match.pk
    ).values_list("player_id", "team"):
        teams.setdefault(team, []).append(player_id)
    return _lineup_lock_key(teams[Team.A], teams[Team.B], played_on.get())


def claim_lineup_lock_key(claim: Claim) -> int:
    """The lineup lock key ``lock_draft`` took for ``claim``'s match."""
    return _lineup_lock_key(claim.keys_a, claim.keys_b, claim.match.played_on)


def share_lock_event(event_id: int) -> None:
    """Take the Event row ``FOR KEY SHARE`` until the transaction ends.

    It conflicts with the ``FOR UPDATE`` that ``Event.save()`` and the
    Event API take, so an organizer or club change, or a delete, waits
    for this transaction to commit (ADR 0035). Django has no share mode,
    so this is raw SQL. Call it inside a transaction, before any Match
    lock: nothing takes the Event row lock after a Match lock.
    """
    pk_column = Event._meta.pk.column
    assert pk_column is not None  # noqa: S101 - for mypy: a saved model's key has a column
    quote = connection.ops.quote_name
    table, column = quote(Event._meta.db_table), quote(pk_column)
    with connection.cursor() as cursor:
        cursor.execute(
            f"SELECT 1 FROM {table} WHERE {column} = %s FOR KEY SHARE",  # noqa: S608 - names from the model, id is a parameter
            [event_id],
        )


def hold_event(
    draft: MatchDraft,
    recheck: Callable[[], None],
    *,
    keep_type_of: Match | None = None,
) -> None:
    """Share-lock the draft's Event row, check authority again, set the type.

    Call first inside the write transaction (after only
    ``hold_submitting_account``), before ``lock_draft`` and any
    lookup, lock, or write. ``FOR KEY SHARE`` conflicts with the
    ``FOR UPDATE`` that ``Event.save()`` takes on every save, so the two
    serialize: either the Event change waits until this match commits (an
    organizer or club change then sees the match and refuses), or this
    call waits until the change commits and is judged against the stored
    Event. ``recheck`` raises the caller's fixed-text refusal. Then the
    draft's match type is set. For a new match it is read again from the
    Event's kind as stored under the lock, so a kind change committed
    after ``draft_match`` reaches this match (ADR 0035). A match with no
    Event keeps the type ``draft_match`` gave it: a direct match's label
    (ADR 0128, #555), else the one its Club decides. For a correction
    (``keep_type_of``, the match it corrects) it is that match's stored
    type: a correction never changes a match's type (the maintainer's
    decision on #163). The correction has the old match's Event and Club,
    so the copied type always fits them. The lock lasts until the
    outermost transaction ends; nothing takes the Event row lock after a
    Match lock. With no Event, it runs ``recheck`` alone.
    """
    match = draft.match
    event = match.event
    if event is not None and event.pk is not None:
        share_lock_event(event.pk)
    recheck()
    if keep_type_of is None:
        if event is not None:
            match.match_type = _stored_match_type(event, match.club)
    else:
        # The ledger guard keeps a saved match's type from changing.
        match.match_type = (
            Match.objects.filter(pk=keep_type_of.pk)
            .values_list("match_type", flat=True)
            .get()
        )


def hold_organizer_trial(event_id: int | None) -> bool:
    """Share-lock the Event's Organizer row and say whether it is in trial.

    True when the Organizer is verified and its trial has not ended
    (#371, ADR 0064), False when it is verified and out of its trial,
    both read under ``FOR KEY SHARE``. An Organizer that is not verified
    under the lock (an unverify that committed while this call waited)
    raises ``MatchPermissionDenied``: "not verified" never means trusted.
    False with no Event.

    The lock conflicts with the ``FOR UPDATE`` that ``verify_organizer``,
    ``unverify_organizer``, the trial end, and Account deletion take, so
    a trial that starts or ends while this match is written waits for its
    commit, or this call waits and reads the new state. Lock order: take
    it after the Players' share locks (``refuse_inactive_players(...,
    lock=True)``), because Account deletion locks the Player and then
    each Organizer of its memberships and reports ``FOR UPDATE``; and
    before the submitter lock, after which nothing new is locked. The
    other Organizer ``FOR UPDATE`` paths lock no Event, Player, or Match.
    """
    if event_id is None:
        return False
    organizer_id: int | None = (
        Event.objects.filter(pk=event_id).values_list("organizer_id", flat=True).first()
    )
    if organizer_id is None:
        raise MatchPermissionDenied
    pk_column = Organizer._meta.pk.column
    assert pk_column is not None  # noqa: S101 - for mypy: a saved model's key has a column
    quote = connection.ops.quote_name
    table, column = quote(Organizer._meta.db_table), quote(pk_column)
    with connection.cursor() as cursor:
        cursor.execute(
            f"SELECT verified_at IS NOT NULL, trial_ended_at IS NULL "  # noqa: S608 - names from the model, id is a parameter
            f"FROM {table} WHERE {column} = %s FOR KEY SHARE",
            [organizer_id],
        )
        row = cursor.fetchone()
    if row is None or not row[0]:
        raise MatchPermissionDenied
    return bool(row[1])


def _key_share_row(model: type[Model], **columns: int) -> bool:
    """Lock ``model``'s row with these column values ``FOR KEY SHARE`` until
    the transaction ends. False when there is none. Django has no key share
    mode, so this is raw SQL, as in ``apps.accounts.locks``."""
    quote = connection.ops.quote_name
    where = " AND ".join(f"{quote(column)} = %s" for column in columns)
    with connection.cursor() as cursor:
        cursor.execute(
            f"SELECT 1 FROM {quote(model._meta.db_table)} WHERE {where} FOR KEY SHARE",  # noqa: S608 - names from the model and this module's keywords
            list(columns.values()),
        )
        return cursor.fetchone() is not None


def hold_direct_authority(
    application: "PartnerApplication", *, club_id: int | None = None
) -> bool:
    """Share-lock the application row, check its direct authority again,
    and say whether it is in its trial.

    With ``club_id``, the Club a direct match names, the Club must still
    grant the application (#556). Pass it for what puts a result under the
    Club's name: a new match, a correction, the application's vouch, and a
    moderator's release. A void leaves it out.

    Takes the row ``FOR KEY SHARE``, then reads ``has_direct_authority``
    (ADR 0128, #555), and raises ``MatchPermissionDenied`` (fixed text)
    when it no longer holds. True when the application is in its trial
    (#557: approved for direct submission, ``direct_trial_ended_at``
    empty), read by the locking query itself. The lock conflicts with the
    ``FOR UPDATE`` the approval service takes (suspend, revoke, withdraw
    the direct approval, narrow the Scope Set) and the trial end
    (``apps.partners.trials``), so such a change that commits while
    this call waits is seen, and one that starts later waits for this
    transaction.

    With a Club, three rows are locked ``FOR KEY SHARE``, in this order:

    1. the Club, which must not be taken down (#888). A removal through
       ``apps.partners.club_grants`` holds it ``FOR UPDATE`` and then takes the grant,
       and the new Match's foreign key needs it at commit, so taking the grant first
       would deadlock;
    2. the application. Deleting one locks it and then its grants;
    3. the grant, so a delete of its row that holds neither of the others
       is waited for, or waits, too.

    So a transaction that holds a Club ``FOR UPDATE`` must never then take
    a lineup lock, lock a Match row, or lock a Player row in a mode that
    conflicts with ``FOR KEY SHARE``: this call waits for the Club while
    it holds those.

    Lock order. ``record_match`` takes it after the Players' share locks
    and ``hold_organizer_trial``, and before the submitter lock, after
    which nothing new is locked. ``edit_match`` takes it after the
    lineup locks, the Match row lock, the Players' share locks, and
    ``hold_organizer_trial``; ``void_match`` after the lineup lock, the
    Match row lock, and ``hold_organizer_trial``, and so does
    ``resolve_dispute`` for a direct match; ``vouch_for_match`` by the
    application after the lineup lock and the Match row lock, before the
    flag rows (#558); a moderator's release
    of an application's trial match (#557) after the lineup lock and the
    Match row lock. So the application row is always locked after any
    Match or Player row, with one exception: ``record_match`` then locks
    the pending duplicate its direct submission confirms (#558), which
    waits on no one, since every path to that row takes the lineup lock
    it already holds. A path that holds an application row ``FOR
    UPDATE`` (the approval service, the trial end, and Account deletion)
    must never then lock a Match or Player row, or take a lineup lock: it
    would wait on a transaction that waits on it. That is why a revocation
    only stores the run that voids the trial matches (#559). Account
    deletion locks the Player before the Account's applications, which
    keeps that order.
    """
    if club_id is not None and not hold_shown_club(club_id):
        raise MatchPermissionDenied
    pk_column = application._meta.pk.column
    assert pk_column is not None  # noqa: S101 - for mypy: a saved model's key has a column
    quote = connection.ops.quote_name
    table, column = quote(application._meta.db_table), quote(pk_column)
    with connection.cursor() as cursor:
        cursor.execute(
            f"SELECT direct_trial_ended_at IS NULL FROM {table} "  # noqa: S608 - names from the model, id is a parameter
            f"WHERE {column} = %s FOR KEY SHARE",
            [application.pk],
        )
        row = cursor.fetchone()
    if row is None:
        raise MatchPermissionDenied
    if club_id is not None and not _key_share_row(
        ClubApplicationGrant, club_id=club_id, application_id=application.pk
    ):
        raise MatchPermissionDenied
    if not has_direct_authority(application):
        raise MatchPermissionDenied
    # Direct authority needs the direct approval, so an empty trial end
    # means the application is in its trial.
    return bool(row[0])


def hold_revocation(application: "PartnerApplication") -> bool:
    """Share-lock the application row and say whether it is revoked (#559).

    Takes the row ``FOR KEY SHARE``, in ``hold_direct_authority``'s place
    in the lock order: last, after the lineup lock and the Match row. So a
    revocation that commits while this call waits is seen, and one that
    starts later waits for this transaction. A suspended application is
    not revoked. A row that is gone counts as revoked.
    """
    pk_column = application._meta.pk.column
    assert pk_column is not None  # noqa: S101 - for mypy: a saved model's key has a column
    quote = connection.ops.quote_name
    table, column = quote(application._meta.db_table), quote(pk_column)
    with connection.cursor() as cursor:
        cursor.execute(
            f"SELECT revoked_at IS NOT NULL FROM {table} "  # noqa: S608 - names from the model, id is a parameter
            f"WHERE {column} = %s FOR KEY SHARE",
            [application.pk],
        )
        row = cursor.fetchone()
    return row is None or bool(row[0])


def lock_draft(draft: MatchDraft, *, also: Sequence[int] = ()) -> None:
    """Take the draft's advisory locks: its external id's, then the lineups'.

    The lineup locks are the draft's and any in ``also`` (an edit passes
    the old match's), without repeats and in key order. Call inside a
    transaction. The locks last until the outermost transaction ends.
    Take them before any row lock, as every path does, so a row lock never
    waits behind an advisory lock in one path and the other way round in
    another.
    """
    match = draft.match
    application = match.submitted_by_application
    if match.external_id and application is not None:
        _advisory_lock(_external_id_lock_key(application.pk, match.external_id))
    lineup = _lineup_lock_key(draft.keys_a, draft.keys_b, match.played_on)
    for key in sorted({lineup, *also}):
        _advisory_lock(key)


def check_external_id(draft: MatchDraft, *, replaces: Match | None = None) -> None:
    """Refuse an external id its application already used, in any status.

    ``replaces`` is the voided Match an edit corrects, whose external id
    the correction keeps. Call after ``lock_draft``. The bulk check (#296,
    ADR 0092) reaches it through ``check_duplicates`` without the lock,
    so its answer may be stale by the time the match is submitted.
    """
    match = draft.match
    application = match.submitted_by_application
    if not match.external_id or application is None:
        return
    existing = _external_id_match(application, match.external_id)
    if existing is not None and (replaces is None or existing.pk != replaces.pk):
        # The same application submitted it, so the code is named.
        raise DuplicateMatchError(
            DuplicateKind.DUPLICATE_EXTERNAL_ID, existing.public_code
        )


def near_duplicates(draft: MatchDraft) -> list[Match]:
    """Matches that are not voided with the draft's lineup and date, whatever
    their scores.

    Call after ``lock_draft``.
    """
    return live_matches(draft.keys_a, draft.keys_b, draft.match.played_on)


# The rule in the ``match.trial_record`` event's ``after`` of a direct
# match recorded pending because it repeats a result that rests on its
# players (``repeats_unsettled``, #558). No moderator releases one.
REPEAT_RULE = "repeat"


def _confirmations_by(actor: "Actor") -> "QuerySet[AuditEvent]":
    """The ``match.confirm`` Audit Events by which ``actor`` moved a match
    from pending to confirmed, whatever the path or rule.

    The event ``record_match`` writes when it creates a match confirmed is
    left out: its ``before`` is empty.
    """
    events = AuditEvent.objects.filter(
        target_content_type__app_label=Match._meta.app_label,
        target_content_type__model=Match._meta.model_name,
        action=AuditAction.MATCH_CONFIRM,
        before__isnull=False,
    )
    if isinstance(actor, get_application_model()):
        return events.filter(actor_application_id=actor.pk)
    return events.filter(actor_user_id=actor.pk)


def _rest_on_players(
    matches: "QuerySet[Match]", application: "PartnerApplication"
) -> "QuerySet[Match]":
    """Those of ``matches`` whose result ``application`` must leave to
    their players (#558).

    - A match it submitted: a trial match of either kind, in any status,
      or one with a standing dispute.
    - A match it did not submit but confirmed (``_confirmations_by``), such
      as a player's report its duplicate confirmed, sent directly or for an
      Event: only with a standing dispute.

    A standing dispute is on a disputed or voided match, from a player who
    never withdrew it. Only the application's own actions are read, on
    purpose: a report it never touched is left out, so a ``pending``
    answer never tells it about another's dispute.
    """
    withdrawn = MatchConfirmation.objects.filter(
        match=OuterRef("match"),
        player=OuterRef("player"),
        decision=ConfirmationDecision.WITHDRAW,
    )
    disputes = MatchConfirmation.objects.filter(
        ~Exists(withdrawn),
        match=OuterRef("pk"),
        decision=ConfirmationDecision.DISPUTE,
    )
    confirmed_by_it = _confirmations_by(application).filter(
        target_object_id=Cast(OuterRef("pk"), CharField())
    )
    own = Q(submitted_by_application_id=application.pk)
    standing_dispute = Q(status__in=(MatchStatus.DISPUTED, MatchStatus.VOIDED)) & Q(
        Exists(disputes)
    )
    return matches.filter(
        (own & (Q(application_trial=True) | Q(organizer_trial=True)))
        | (standing_dispute & (own | Q(Exists(confirmed_by_it))))
    )


def repeats_unsettled(draft: MatchDraft, application: "PartnerApplication") -> bool:
    """True when ``draft`` repeats a result of ``application``'s that rests
    on its players (``_rest_on_players``, #558): a match it submitted, or
    a player's report its duplicate confirmed, with an Event or without.

    It repeats such an earlier match with the same players
    on the same date, whatever the teams and scores, or with the same two
    teams and scores, in either order, at most ``MATCH_MAX_AGE_DAYS`` days
    away. Such a direct match waits for its players, so voiding a match
    and sending it again, or sending a near copy first, never makes it
    count on the application's word. The earlier match's status does not
    matter. Both ways a direct match is written, ``record_match`` and
    ``edit_match``, call it.

    Reads only. Call it after ``hold_direct_authority`` found the trial
    over: a trial match still being written holds that row's share lock
    and the trial's end waits for it, so every match sent in the trial is
    committed and seen.
    """
    match = draft.match
    near = timedelta(days=MATCH_MAX_AGE_DAYS)
    players = {*draft.keys_a, *draft.keys_b}
    earlier = (
        _rest_on_players(
            Match.objects.filter(
                participants__player_id=draft.keys_a[0],
                played_on__range=(match.played_on - near, match.played_on + near),
            ),
            application,
        )
        .order_by("pk")
        .prefetch_related("participants", "games")
    )
    for candidate in earlier:
        teams: dict[str, list[int]] = {Team.A: [], Team.B: []}
        for participant in candidate.participants.all():
            teams[participant.team].append(participant.player_id)
        if (
            candidate.played_on == match.played_on
            and {*teams[Team.A], *teams[Team.B]} == players
        ):
            return True
        games = sorted(candidate.games.all(), key=lambda game: game.game_number)
        # The fingerprint it would have on the draft's date: the same two
        # teams and scores, in either order.
        moved = match_fingerprint(
            teams[Team.A],
            teams[Team.B],
            match.played_on,
            [(game.team_a_score, game.team_b_score) for game in games],
        )
        if moved == match.fingerprint:
            return True
    return False


def duplicate_error(
    existing: Match,
    viewer: "Actor | None",
    *,
    hint: RepeatHint | None = None,
    restated: Claim | None = None,
    ledger: DayLedger | None = None,
) -> DuplicateMatchError:
    """The error for an exact duplicate of ``existing``.

    It names the code when ``viewer`` (the Account or application that
    acted: the submitter, or an edit's editor) may know it, by
    ``_visible_code``'s rules. ``record_match``, the bulk check (#296, ADR
    0092), and the preview of a results file (#760, which passes its
    ``ledger``) build the errors for stored matches here, so the check and
    the preview name a code only when a submission would. A match
    that an earlier row of a previewed file would add has no code to name.
    """
    user = viewer if isinstance(viewer, get_user_model()) else None
    application = viewer if isinstance(viewer, get_application_model()) else None
    code = _visible_code(existing, user, application, ledger)
    return DuplicateMatchError(
        DuplicateKind.DUPLICATE_MATCH, code, hint=hint, restated=restated
    )


@dataclass
class UnrecordedMatches:
    """The earlier items of one request that passed but are not recorded:
    their stored-form external ids and fingerprints.

    Only the partner bulk check (#296, ADR 0092) has them. A real
    submission records each match before the next is looked up, so its
    lookups find the earlier ones in the Ledger instead.
    """

    external_ids: set[str] = dataclasses.field(default_factory=set)
    fingerprints: set[str] = dataclasses.field(default_factory=set)
    # The fingerprints of the items that have no external id.
    without_id: set[str] = dataclasses.field(default_factory=set)

    def add(self, draft: MatchDraft) -> None:
        """Count ``draft`` as an earlier item that passed."""
        if draft.match.external_id:
            self.external_ids.add(draft.match.external_id)
        else:
            self.without_id.add(draft.match.fingerprint)
        self.fingerprints.add(draft.match.fingerprint)


def check_duplicates(draft: MatchDraft, claim: Claim) -> RepeatPlan:
    """``record_match()``'s duplicate lookups, in its order. ``record_match``
    and the partner bulk check (``check_would_record``, #296, ADR 0092)
    both call it, so the two cannot drift apart. So does the results file
    preview (``check_file_row``, #760).

    First an external id the application already used, in any status
    (``check_external_id``, which raises and names the code). Then
    ``repeats.plan_repeat`` decides whether the match is the same as an
    earlier one, and which earlier ones it may be: its plan is returned, a
    refusal included, since ``record_match`` may still confirm the match
    that refuses.

    ``record_match`` calls it after ``lock_draft``. The bulk check calls
    it without the locks, in a read-only transaction, so its answer may
    be stale by the time the match is submitted. Writes nothing.
    """
    check_external_id(draft)
    return plan_repeat(claim)


def refusal_error(
    plan: RepeatPlan, claim: Claim, submitter: "Actor | None"
) -> DuplicateMatchError:
    """The error for a claim that ``plan`` refused, with what an Organizer
    can change and whether it answers a hold (``repeats.restated_flags``)."""
    if plan.refused_by is None:
        raise ValueError(_NOT_REFUSED)
    return duplicate_error(
        plan.refused_by,
        submitter,
        hint=plan.hint,
        restated=claim if restated_flags(claim) else None,
        ledger=claim.ledger,
    )


def check_file_row(draft: MatchDraft, claim: Claim) -> RepeatPlan:
    """``record_match()``'s duplicate decision for a row of a results file
    that is only previewed (#760): the plan for a match it would record, or
    the ``DuplicateMatchError`` it would raise.

    A duplicate of a match that an earlier row of the file would add names no
    code, since that match has none. Takes no lock, writes nothing, and settles no hold.
    """
    plan = check_duplicates(draft, claim)
    if plan.refused_by is not None:
        raise refusal_error(plan, claim, draft.match.submitted_by_user)
    return plan


def event_counts_at_once(event_id: int) -> bool:
    """Whether a match of this Event counts when its Organizer records it,
    from a plain read: the Organizer is verified and out of its trial.
    ``hold_organizer_trial`` reads the same under the row's lock."""
    return Organizer.objects.filter(
        events__pk=event_id,
        verified_at__isnull=False,
        trial_ended_at__isnull=False,
    ).exists()


def _counts_at_once(draft: MatchDraft) -> bool:
    """Whether ``record_match`` would count an application's ``draft`` at
    once, from plain reads: no trial of the Event's Organizer or of the
    application, and no result it repeats that rests on its players."""
    match = draft.match
    application = match.submitted_by_application
    if match.event_id is not None:
        return event_counts_at_once(match.event_id)
    return (
        application is not None
        and not in_direct_trial(application)
        and not repeats_unsettled(draft, application)
    )


def check_would_record(
    draft: MatchDraft, application: "PartnerApplication", unrecorded: UnrecordedMatches
) -> None:
    """Raise ``DuplicateMatchError`` when ``record_match`` would refuse
    ``draft`` in a batch as a duplicate: the partner bulk check's lookup
    (#296, ADR 0092). Takes no lock and writes nothing, and settles no hold.

    ``unrecorded`` are the request's earlier items that passed. A repeat of
    one raises with no code, since that match has none yet: the same
    external id, or the same scores when either of the two has no id (two
    ids are two matches, as for stored ones).
    """
    match = draft.match
    plan = check_duplicates(
        draft,
        Claim(
            match=match,
            keys_a=draft.keys_a,
            keys_b=draft.keys_b,
            acting=None,
            counts_at_once=_counts_at_once(draft),
        ),
    )
    if match.external_id and match.external_id in unrecorded.external_ids:
        raise DuplicateMatchError(DuplicateKind.DUPLICATE_EXTERNAL_ID, None)
    if plan.refused_by is not None:
        raise duplicate_error(plan.refused_by, application)
    if match.fingerprint in (
        unrecorded.without_id if match.external_id else unrecorded.fingerprints
    ):
        raise DuplicateMatchError(DuplicateKind.DUPLICATE_MATCH, None)


def insert_draft(
    draft: MatchDraft,
    plan: RepeatPlan,
    *,
    status: MatchStatus,
    corrects: Match | None = None,
    organizer_trial: bool = False,
    application_trial: bool = False,
) -> Match:
    """Write the draft's Match, participants, games, and flags.

    Call after ``lock_draft`` and the duplicate checks, in the same
    transaction. ``plan`` is their answer (``repeats``), which must not
    refuse (``ValueError``, and nothing is written): each match in its
    ``holds`` gets a flag, and its ``repeat`` is stored. Returns the new Match. The caller reads ``day_before`` first
    and calls ``send_day_changes`` after, since a new match may hold an
    earlier one, and may let one go that a report told again held.
    That call also schedules the hold notices for the new Match and the
    matches its flags hold (#272). When this writes a confirmed Match with an Event or
    a Partner Application submitter (a direct match, #557) and no
    Submission Batch (a trusted submitter's match or correction), it
    schedules the recorded match notice for
    its players (``schedule_recorded_notice``, #208); a batch path sends
    one notice per player for the whole batch instead. A trial match
    (``organizer_trial``, #371, or ``application_trial``, #557, #558) is written
    pending, and outside a batch it
    schedules the confirmation request for its players instead
    (``schedule_trial_notice``).
    """
    if plan.refused_by is not None:
        raise ValueError(_REFUSED_PLAN)
    match = draft.match
    match.repeat = plan.repeat
    match.another_match = match.another_match or plan.another_match
    match.status = status
    match.corrects = corrects
    match.organizer_trial = organizer_trial
    match.application_trial = application_trial
    _save_new(match)
    # Set the links again now that the Match has its primary key.
    for participant in draft.participants:
        participant.match = match
    for game in draft.games:
        game.match = match
    MatchParticipant.objects.bulk_create(draft.participants)
    Game.objects.bulk_create(draft.games)
    MatchFlag.objects.bulk_create(
        [
            MatchFlag(
                match=match,
                reason=FlagReason.POSSIBLE_DUPLICATE,
                duplicate_of=earlier,
            )
            for earlier in plan.holds
        ]
    )
    if (
        status == MatchStatus.CONFIRMED
        and (
            match.event_id is not None or match.submitted_by_application_id is not None
        )
        and match.submission_batch_id is None
    ):
        schedule_recorded_notice(match)
    if (
        (organizer_trial or application_trial)
        and status == MatchStatus.PENDING
        and match.submission_batch_id is None
    ):
        schedule_trial_notice(match)
    return match


def audit_actor(actor: "Actor | None") -> dict[str, Any]:
    """``record_event`` keyword arguments naming ``actor`` as who acted."""
    if isinstance(actor, get_application_model()):
        return {"actor_application": actor}
    return {"actor": actor}


def _confirmed_by(match: Match, actor: "Actor") -> bool:
    """True when ``actor`` moved ``match`` from pending to confirmed.

    See ``_confirmations_by``. A match ``actor``'s submission created
    confirmed does not count: a plain repeat of that submission is still
    refused with its code (ADR 0011).
    """
    return _confirmations_by(actor).filter(target_object_id=str(match.pk)).exists()


def _confirmable(
    plan: RepeatPlan, draft: MatchDraft, submitter: "Actor"
) -> Match | None:
    """The exact earlier match a trusted submitter's single match may answer
    for, or None.

    That is the one its earlier duplicate confirmed (a retry), and, for a
    match with no external id, the one that refuses it or else the oldest
    one still pending that no trusted match tells again. A match with an external id confirms nothing (#712):
    a second real match could not be told from a retry, so it is recorded
    beside the report instead. ``_confirm_pending_duplicate`` decides.
    """
    if plan.refused_by is not None:
        for earlier in plan.exact:
            if earlier.status == MatchStatus.CONFIRMED and _confirmed_by(
                earlier, submitter
            ):
                return earlier
    if draft.match.external_id:
        return None
    if plan.refused_by is not None:
        return plan.refused_by
    return next(
        (
            match
            for match in plan.exact
            if match.status == MatchStatus.PENDING and match.pk not in plan.told_again
        ),
        None,
    )


def _confirm_pending_duplicate(
    existing: Match, actor: "Actor", *, direct: bool = False
) -> Match | None:
    """Confirm ``existing`` if it is still pending, under a row lock.

    ``direct`` is True for an application's direct submission (#558): it
    confirms only a player's self-report (an Account's, with no Event and
    no Club) whose correction chain had no dispute settled or corrected
    away (``dispute_settled``). Its Audit Event's ``after`` names the rule
    ``direct_duplicate``.

    Returns the confirmed Match, or None when it is no longer pending. A
    confirmed Match that ``actor`` itself confirmed (a retry of the same
    submission) is returned unchanged, with no new Audit Event, signal, or
    notice. A Match it confirms schedules the recorded match notice for
    its players (``schedule_recorded_notice``, #208). Raises
    ``DuplicateMatchError`` for a pending match no duplicate confirms: a
    trial or direct match, and, for an actor who plays in it, one whose
    correction chain had a dispute that was settled or corrected away
    (``settled_own_dispute``, #596).
    """
    locked = Match.objects.select_for_update().get(pk=existing.pk)
    if locked.status == MatchStatus.CONFIRMED and _confirmed_by(locked, actor):
        return locked
    if locked.status != MatchStatus.PENDING:
        return None
    if locked.organizer_trial or (
        locked.event_id is None and locked.submitted_by_application_id is not None
    ):
        # A trial match counts only on its players' confirmations or a
        # moderator's release, never on an Organizer's duplicate (#371),
        # and so does every pending direct match, in its application's
        # trial or not (ADR 0128, #557).
        raise duplicate_error(locked, actor)
    if settled_own_dispute(actor, locked):
        # The actor plays in it, and a dispute on it or on an earlier match
        # of its chain was settled or corrected away: a player on each
        # team, or another member, confirms it (ADR 0034's own-result rule,
        # #596).
        raise duplicate_error(locked, actor)
    if direct and (
        locked.match_type != MatchType.SELF_REPORTED
        or locked.event_id is not None
        or locked.club_id is not None
        or locked.submitted_by_user_id is None
        or dispute_settled(locked.pk)
    ):
        # A direct submission confirms only a player's own report, and
        # none whose players disputed it before a correction: that one
        # waits for a player on each team (#558).
        raise duplicate_error(locked, actor)
    day = day_before(linked(locked), changing=locked)
    before = snapshot(locked, ["status"])
    locked.status = MatchStatus.CONFIRMED
    locked.save(update_fields=["status"])
    after = snapshot(locked, ["status"])
    if direct:
        after["rule"] = DIRECT_DUPLICATE_RULE
    record_event(
        action=AuditAction.MATCH_CONFIRM,
        target=locked,
        before=before,
        after=after,
        **audit_actor(actor),
    )
    match_confirmed.send(sender=Match, match=locked)
    # The confirmed report may hold another sender's match now (#712).
    send_day_changes(day, changed=locked)
    # The other team never confirmed it: its players are told, as for a
    # match the Organizer recorded (#208, ADR 0041).
    schedule_recorded_notice(locked)
    return locked


def check_batch(
    batch: SubmissionBatch,
    *,
    submitted_by_user: "_User | None",
    submitted_by_application: "PartnerApplication | None",
    event: "Event | None",
    club: "Club | None",
) -> None:
    """Refuse a batch that does not fit the submission, with fixed text.

    Raises ``ValueError`` (``BATCH_REFUSED``) for a batch with no stored
    row, a batch whose stored submitter is not exactly this submission's
    (the same Account, or the same application, and no other), a batch
    whose stored Event is set and is not the match's, or one whose stored
    Club is set and is not the match's. A batch with no Event or no Club
    accepts any value there. The batch's values are read from the
    database by its id, never from the instance, so a batch changed in
    memory cannot link a match into another submitter's batch.
    """
    user_id = submitted_by_user.pk if submitted_by_user is not None else None
    application_id = (
        submitted_by_application.pk if submitted_by_application is not None else None
    )
    event_id = event.pk if event is not None else None
    club_id = club.pk if club is not None else None
    stored = (
        SubmissionBatch.objects.filter(pk=batch.pk)
        .values(
            "submitted_by_user_id",
            "submitted_by_application_id",
            "event_id",
            "club_id",
        )
        .first()
        if batch.pk is not None
        else None
    )
    fits = (
        stored is not None
        and stored["submitted_by_user_id"] == user_id
        and stored["submitted_by_application_id"] == application_id
        and stored["event_id"] in (None, event_id)
        and stored["club_id"] in (None, club_id)
    )
    if not fits:
        raise ValueError(BATCH_REFUSED)


def _submitter_check(
    *,
    team_a: Sequence[Player],
    team_b: Sequence[Player],
    event: "Event | None",
    club: "Club | None",
    submitted_by_user: "_User | None",
    submitted_by_application: "PartnerApplication | None",
) -> Callable[[], None]:
    """The check that each submitter given may submit the match.

    ``record_match`` runs it first and again under the Event's lock
    (``hold_event``). Every submitter given is checked, so an unsaved
    second one cannot skip the check. Zero, or two permitted ones, fail
    the model's one-submitter rule in ``_clean_all``, before anything is
    written.
    """
    submission = MatchSubmission(
        event=event,
        club=club,
        player_ids=frozenset(_player_keys(team_a) + _player_keys(team_b)),
    )

    def check_submitters() -> None:
        if submitted_by_user is not None:
            check_can_create_match(submitted_by_user, submission)
        if submitted_by_application is not None:
            check_can_create_match(submitted_by_application, submission)

    return check_submitters


def check_match_submission(
    *,
    format: str,
    team_a: Sequence[Player],
    team_b: Sequence[Player],
    games: Sequence[tuple[int, int]],
    played_on: date,
    best_of: int | None = None,
    game_target: int | None = None,
    scoring_type: str | None = None,
    win_by: int | None = None,
    score_cap: int | None = None,
    submitted_by_user: "_User | None" = None,
    submitted_by_application: "PartnerApplication | None" = None,
    external_id: str = "",
    event: "Event | None" = None,
    club: "Club | None" = None,
    played_at: datetime | None = None,
    played_at_utc_offset: int | None = None,
    location: str = "",
    event_label: str = "",
    bracket_label: str = "",
    sequence: int = 0,
    submission_batch: SubmissionBatch | None = None,
    match_type: str | None = None,
    received_on: date | None = None,
    match_number: int | None = None,
) -> MatchDraft:
    """Run ``record_match``'s checks that come before any lock or write.

    The same keyword arguments as ``record_match``, and the same checks
    in the same order: each submitter's permission
    (``MatchPermissionDenied``, before any validation detail), then the
    batch (``ValueError``, ``BATCH_REFUSED``), then a Player whose
    Account is inactive (``MatchValidationError``, ``unknown_player``),
    then the ``match_type`` rules (``direct_match_type_issues``,
    ``MatchValidationError`` on ``match_type``, ADR 0128, #555), then
    the Event's stored dates, ``validate_match``, and the model rules
    (``draft_match``, ``MatchValidationError``). Returns the
    validated, unsaved draft. It writes nothing and takes no lock, so it
    cannot tell a duplicate (``record_match`` checks that under its
    locks), and a later ``record_match`` checks everything again.

    A match played more than ``MATCH_MAX_AGE_DAYS`` days before the UTC
    day OPEN received it is refused (``too_old`` on ``played_on``, #594,
    ADR 0133). That day is today, unless ``received_on`` names it. Two
    server-side callers pass one: the CSV upload, the stored day its file
    was uploaded, and the DEBUG-only development seed
    (``apps/devdata/insights.py``), the day the match was played. Never
    take it from a client.

    ``record_match`` calls it, and the bulk check (#296, ADR 0092) calls
    it alone, through ``submission_format.check_submission``, then
    ``check_would_record``, the duplicate lookups ``record_match`` also
    makes, without the locks, so its answer may be stale by the time the
    match is submitted. The preview of a results file
    (``results_files.preview_results_file``, #760) does not: it does these
    checks once for the whole file, then calls ``draft_match`` for each
    row, so a new check here must be added there too.
    """
    keys_a = _player_keys(team_a)
    keys_b = _player_keys(team_b)
    _submitter_check(
        team_a=team_a,
        team_b=team_b,
        event=event,
        club=club,
        submitted_by_user=submitted_by_user,
        submitted_by_application=submitted_by_application,
    )()
    if submission_batch is not None:
        check_batch(
            submission_batch,
            submitted_by_user=submitted_by_user,
            submitted_by_application=submitted_by_application,
            event=event,
            club=club,
        )
    refuse_inactive_players(keys_a, keys_b)
    type_issues = direct_match_type_issues(
        event=event,
        submitted_by_application=submitted_by_application,
        match_type=match_type,
    )
    if type_issues:
        raise MatchValidationError(type_issues)
    if received_on is None:
        received_on = timezone.now().astimezone(UTC).date()
    return draft_match(
        format=format,
        team_a=team_a,
        team_b=team_b,
        games=games,
        played_on=played_on,
        best_of=best_of,
        game_target=game_target,
        scoring_type=scoring_type,
        win_by=win_by,
        score_cap=score_cap,
        submitted_by_user=submitted_by_user,
        submitted_by_application=submitted_by_application,
        external_id=external_id,
        event=event,
        club=club,
        played_at=played_at,
        played_at_utc_offset=played_at_utc_offset,
        location=location,
        event_label=event_label,
        bracket_label=bracket_label,
        sequence=sequence,
        submission_batch=submission_batch,
        match_type=match_type,
        match_number=match_number,
        earliest=earliest_played_on(received_on),
    )


def record_match(
    *,
    format: str,
    team_a: Sequence[Player],
    team_b: Sequence[Player],
    games: Sequence[tuple[int, int]],
    played_on: date,
    best_of: int | None = None,
    game_target: int | None = None,
    scoring_type: str | None = None,
    win_by: int | None = None,
    score_cap: int | None = None,
    submitted_by_user: "_User | None" = None,
    submitted_by_application: "PartnerApplication | None" = None,
    external_id: str = "",
    event: "Event | None" = None,
    club: "Club | None" = None,
    played_at: datetime | None = None,
    played_at_utc_offset: int | None = None,
    location: str = "",
    event_label: str = "",
    bracket_label: str = "",
    sequence: int = 0,
    submission_batch: SubmissionBatch | None = None,
    match_type: str | None = None,
    received_on: date | None = None,
    match_number: int | None = None,
    separate_from: Collection[str] = (),
    file_rows: Sequence[FileRow] = (),
) -> RecordedMatch:
    """Validate a submission, check it for duplicates, and add it to the ledger.

    Teams are saved Players. Raises ``MatchPermissionDenied`` when the
    submitter may not submit this match (checked first, before any
    validation, lookup, lock, or write), ``MatchValidationError`` for a
    score or model rule, ``DuplicateMatchError`` for an exact duplicate or
    a repeated external id, and writes nothing in any of these cases. Every
    submitter given is checked. With no submitter there is nothing to
    check, and with two permitted ones the model rules refuse the match as
    a ``MatchValidationError``. ``repeats.plan_repeat`` decides what
    repeats an earlier match (#712, ADR 0148), from the external id,
    ``match_number`` (an Organizer's own number for the match),
    ``file_rows`` (the matches its results file lists with these teams and
    this date), and ``separate_from`` (the OPEN Codes of the reports a
    player says this is another match than). A match that may repeat one is
    saved with a ``possible_duplicate`` flag per earlier Match. A caller
    that catches the ``DuplicateMatchError``, or lets it through, calls
    ``workflow.settle_restated`` with it after this transaction ended.

    ``submission_batch`` is the upload this match came in (a batch path,
    #71 or #72); a single submission leaves it empty. It is checked right
    after the permissions and before validation (``check_batch``): a
    batch that does not fit raises ``ValueError`` (``BATCH_REFUSED``) and
    nothing is written. A submission with a batch never confirms a pending
    exact duplicate: it raises ``DuplicateMatchError`` like any other exact
    duplicate and writes nothing (ADR 0036), so an upload never confirms a
    match its rows did not create.

    A match with an Event comes from a permitted non-self submitter, one
    with event authority (decision F4, ADR 0021), and is created
    confirmed, with a ``match.confirm`` Audit Event naming the submitter
    and one ``match_confirmed`` signal. The exception is an Organizer in
    its trial (#371, ADR 0064), read under its share lock
    (``hold_organizer_trial``): its match is a trial match
    (``organizer_trial``), created pending with one ``match.trial_record``
    Audit Event naming the submitter (``after.rule`` is ``trial``) and no
    ``match.confirm`` or signal,
    and its exact duplicate of a pending Match raises instead of
    confirming it. No submitter's duplicate ever confirms a pending trial
    match. An Account's match with a Club and no Event
    is refused with ``MatchPermissionDenied`` (ADR 0021), and so is an
    application's whose Club does not grant it (#556). A direct match
    (no Event, an application with direct authority, ADR 0128, #555)
    stores the app's ``match_type`` label and follows the
    application's trial the same way (#557): in it, a trial match
    (``application_trial``), pending with one ``match.trial_record``, and
    out of it confirmed, with its ``match.confirm`` and signal, unless it
    repeats a result of the application's that rests on its players
    (``repeats_unsettled``, #558): then it is a trial match too
    (``after.rule`` is ``REPEAT_RULE``). Out of the trial its exact duplicate,
    sent without a batch and with no external id, confirms a player's
    pending self-report (``_confirm_pending_duplicate``, #558), but not
    when it repeats such a result. With an external id, which every
    partner endpoint requires, it is recorded beside the report instead
    (#712), and the report never counts as well. In the trial it confirms none, and no submitter's duplicate
    confirms a pending direct match: both raise ``DuplicateMatchError``.
    The app's
    direct authority and trial, and the grant of a Club the match names,
    are read again under their rows' share locks
    (``hold_direct_authority``), after the Players' share locks and
    before the submitter lock, so a suspension, a withdrawal, or a removed
    grant that commits meanwhile refuses it with ``MatchPermissionDenied``. A
    self-submission
    (no Event, no Club, decision F1) is created pending. Such a submitter's
    exact duplicate of a pending Match, sent without a batch and without
    an external id, confirms that Match the same way instead of raising,
    and returns it with ``created=False``, unless the submitter plays in
    it and a dispute on it, or on a match it corrects, was settled or
    corrected away (``settled_own_dispute``, #596), which raises. A retry
    of that submission by the
    same submitter returns the same result, with no new Audit Event or
    signal. An exact duplicate
    of a Match in any other status, or from a self-submitter, still
    raises. Each earlier
    match that stops counting because of the new one gets
    ``match_changed`` with ``change=hold``, and each that starts to, with
    ``release``: a player's report that held it is now told again (ADR
    0148). Signals are sent inside the
    transaction (``apps.matches.signals``).

    ``match_type`` is a direct match's label, checked after the inactive
    players and before validation (``direct_match_type_issues``): an
    application with no Event must send one of ``DIRECT_MATCH_TYPES``,
    and a type sent with an Event, or by an Account, is refused, each a
    ``MatchValidationError`` on ``match_type``.

    A new match with an Event, and a new direct match, then gets one signal-only
    ``unusual_submission`` flag per unusual submission rule that fires
    (``apps.matches.unusual.flag_unusual_submission``, #206, ADR 0049):
    the last step of the write transaction, after every signal, under the
    submitter's advisory lock (``submitter_lock_key``), after which the
    call takes no new lock (see ``submitter_lock_key`` for why it adds no
    deadlock). It reads only stored values by id, and holds nothing.

    A team that names a Player whose Account is inactive raises
    ``MatchValidationError`` (code ``unknown_player``) right after the
    batch check (ADR 0048). Then ``draft_match`` reads the Event's stored
    dates and ``validate_match`` refuses a ``played_on`` outside them
    (``outside_event_dates``, #207, ADR 0052), or more than
    ``MATCH_MAX_AGE_DAYS`` days before today in UTC (``too_old``, #594,
    ADR 0133), before the model rules. The CSV upload passes the UTC day
    its file was uploaded as ``received_on``, in place of today, and the
    DEBUG-only development seed (``apps/devdata/insights.py``) passes the
    day the match was played; no other path passes it, and it never comes
    from a client.

    For a match with an Event, the write transaction first share-locks the
    Event row and checks every submitter again (``hold_event``), so an
    organizer change made after the first check is caught before any
    lookup, lock, or write, with the same ``MatchPermissionDenied``.

    Call it in its own transaction, never several times inside one outer
    ``transaction.atomic()``. Its advisory locks (an external id lock, then
    a lineup lock) last until the outermost transaction ends, so two
    callers that each record several matches in one outer transaction can
    deadlock, whatever order they sort them in. For a match with an
    Event, the submitter lock is taken last and the call takes no new lock
    after it; before it the call holds only share, advisory, and
    lineup-covered row locks, so it adds no deadlock
    (``submitter_lock_key``). After such a call returns,
    a caller must not take another lock in the same transaction, except
    on a row it already holds. ``create_match``'s ``confirm_match`` runs
    only for a self-submission, which takes no submitter lock. A batch
    path (#71, #72) must
    record each match in its own transaction and report a result per
    match; an all-or-nothing mode (deferred, ADR 0036) must get its
    all-or-nothing result another way.
    """
    keys_a = _player_keys(team_a)
    keys_b = _player_keys(team_b)
    check_submitters = _submitter_check(
        team_a=team_a,
        team_b=team_b,
        event=event,
        club=club,
        submitted_by_user=submitted_by_user,
        submitted_by_application=submitted_by_application,
    )
    draft = check_match_submission(
        format=format,
        team_a=team_a,
        team_b=team_b,
        games=games,
        played_on=played_on,
        best_of=best_of,
        game_target=game_target,
        scoring_type=scoring_type,
        win_by=win_by,
        score_cap=score_cap,
        submitted_by_user=submitted_by_user,
        submitted_by_application=submitted_by_application,
        external_id=external_id,
        event=event,
        club=club,
        played_at=played_at,
        played_at_utc_offset=played_at_utc_offset,
        location=location,
        event_label=event_label,
        bracket_label=bracket_label,
        sequence=sequence,
        submission_batch=submission_batch,
        match_type=match_type,
        received_on=received_on,
        match_number=match_number,
    )
    # A permitted submission with an Event comes from a submitter with event
    # authority. It is created confirmed unless the Organizer is in its trial (read
    # under the lock below, #371).
    trusted = event is not None
    # A direct match (ADR 0128, #555): no Event, from an application with
    # direct authority, checked above and again under the application
    # row's lock below. It is created confirmed unless the app is in its
    # trial (read under that lock, #557) or repeats a result that rests on
    # its players (#558), and gets the unusual submission
    # flags.
    direct = event is None and submitted_by_application is not None
    submitter: Actor | None = submitted_by_user or submitted_by_application

    with transaction.atomic():
        # The submitting Account first: an Account deletion this call
        # waited on refuses it, and a later one waits for its commit
        # (ADR 0048).
        hold_submitting_account(submitted_by_user)
        # Holds the Event fixed until commit, checks the submitters again,
        # and takes the kind under that lock (ADR 0035).
        hold_event(draft, check_submitters)
        lock_draft(draft)
        # Again under the Players' share locks: an Account deletion that
        # holds a Player commits before this reads it (ADR 0048).
        refuse_inactive_players(keys_a, keys_b, lock=True)
        # The Organizer's trial, read under its share lock (#371, ADR
        # 0064), after the Players' locks as Account deletion orders them.
        trial = trusted and hold_organizer_trial(event.pk if event else None)
        application_trial = False
        trial_rule = "trial"
        if direct:
            # The app's direct authority and its trial, and the Club's
            # grant (#556), again under share locks, in the trial's slot:
            # after the Players' locks, before the submitter lock (ADR
            # 0128, #555).
            assert submitted_by_application is not None  # noqa: S101 - for mypy: direct means it is set
            application_trial = hold_direct_authority(
                submitted_by_application, club_id=club.pk if club is not None else None
            )
            if not application_trial and repeats_unsettled(
                draft, submitted_by_application
            ):
                # Out of the trial, a result that rests on its players
                # still does when it is sent again (#558).
                application_trial, trial_rule = True, REPEAT_RULE
        # A trusted submitter's match counts at once, outside its trial.
        confirms = (trusted or direct) and not (trial or application_trial)
        claim = Claim(
            match=draft.match,
            keys_a=draft.keys_a,
            keys_b=draft.keys_b,
            acting=None if submitted_by_user is None else submitted_by_user.pk,
            counts_at_once=confirms,
            separate_from=frozenset(separate_from),
            file_rows=tuple(file_rows),
        )
        plan = check_duplicates(draft, claim)
        # A batch submission never confirms a pending match: it is reported
        # as a duplicate instead (ADR 0036). Nor does an Organizer in its
        # trial: its duplicate raises too (#371). Nor does an application
        # in its trial, or one repeating a result that rests on its
        # players (#558).
        if confirms and submitter is not None and submission_batch is None:
            # The match may change while this call waits for its row lock
            # (a void, a confirmation). The lineup lock stops any new
            # duplicate from appearing, so one more look is enough. For a
            # direct submission this locks a Match row after the
            # application row. No cycle forms: every path takes the lineup
            # lock, which this call holds, before that Match row.
            for _attempt in range(2):
                existing = _confirmable(plan, draft, submitter)
                if existing is None:
                    break
                confirmed = _confirm_pending_duplicate(
                    existing, submitter, direct=direct
                )
                if confirmed is not None:
                    return RecordedMatch(match=confirmed, created=False)
                plan = check_duplicates(draft, claim)
        if plan.refused_by is not None:
            raise refusal_error(plan, claim, submitter)

        status = MatchStatus.CONFIRMED if confirms else MatchStatus.PENDING
        before = day_before(near_duplicates(draft))
        match = insert_draft(
            draft,
            plan,
            status=status,
            organizer_trial=trial,
            application_trial=application_trial,
        )
        if confirms:
            record_event(
                action=AuditAction.MATCH_CONFIRM,
                target=match,
                before=None,
                after=snapshot(match, ["status"]),
                **audit_actor(submitter),
            )
            match_confirmed.send(sender=Match, match=match)
        elif trial or application_trial:
            # A trial match (#371, #557) is pending, so it gets no match.confirm,
            # but its recording is still audited (owner's decision on ADR
            # 0085, #32).
            record_event(
                action=AuditAction.MATCH_TRIAL_RECORD,
                target=match,
                before=None,
                after={**snapshot(match, ["status"]), "rule": trial_rule},
                **audit_actor(submitter),
            )
        send_day_changes(before, changed=match)
        if (trusted or direct) and submitter is not None:
            # Last: the submitter's lock, then the signal-only flags
            # (#206). No new lock after this one. Everything locked before
            # it is a share lock, an advisory lock, or a Match row the
            # lineup lock covers, so no waiter holds a row this call needs.
            _advisory_lock(submitter_lock_key(submitter))
            flag_unusual_submission(match)
    return RecordedMatch(match=match, created=True)
