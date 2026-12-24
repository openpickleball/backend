"""Personal insights: what a player may see about their own matches.

The activity calendar (issue #726) counts the matches that count toward
ratings (``Match.objects.counted()``) on each day the player played. The
summary (issue #725) lists the player's counted matches in one format,
with their close games, comebacks and deciding games (issue #784), points,
streaks, and variety of play. The recaps of a season, a month, and
an Event (issues #737 and #782, ``apps.insights.recap``) read the same
matches through ``own_matches()``, and so do the milestones (issue #785,
``apps.insights.milestones``), over every counted match.
Every value is a plain count of stored results and game scores, or a
plain fraction of two counts. Nothing here is rating math (hard rule 2),
and no rating is read.
The caller (``apps.insights.api``) passes the signed-in Account, so only
its own Player is ever read.
"""

from dataclasses import dataclass
from datetime import date, timedelta
from enum import StrEnum
from typing import TYPE_CHECKING, TypedDict, cast

from django.db.models import Count, F, OuterRef, Q, Subquery, Sum

from apps.matches.models import Match, MatchFormat, MatchParticipant, Team
from apps.matches.services import latest_played_on
from apps.ratings.stats import Outcome, games_won, outcome

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    from django.contrib.auth.models import _User
    from django.db.models import QuerySet

# The longest range in one request, both ends included: any calendar year.
ACTIVITY_MAX_DAYS = 366
_LONGEST = timedelta(days=ACTIVITY_MAX_DAYS - 1)


@dataclass(frozen=True, slots=True)
class ActivityRange:
    """The dates an activity calendar covers, both included."""

    start: date
    end: date


class ActivityRangeRefused(Exception):
    """A range OPEN does not answer. ``message`` names no submitted value."""

    def __init__(self, field: str, code: str, message: str) -> None:
        super().__init__(message)
        self.field = field
        self.code = code
        self.message = message


class DayCount(TypedDict):
    """One day played, and how many counted matches it has."""

    played_on: date
    matches_played: int


def activity_range(start: date | None, end: date | None) -> ActivityRange:
    """The range to answer for the dates asked, either of which may be None.

    The default end is the latest date OPEN accepts for a match now, so a
    match just recorded in a time zone ahead of UTC is in it. The default
    start makes the range as long as it may be. Raises
    ``ActivityRangeRefused`` for a range that is backwards or too long.
    """
    if end is None:
        end = latest_played_on()
    if start is None:
        # No date is earlier than date.min.
        start = end - min(_LONGEST, end - date.min)
    if end < start:
        raise ActivityRangeRefused(
            "end_date",
            "end_before_start",
            "The end date cannot be before the start date.",
        )
    if end - start > _LONGEST:
        raise ActivityRangeRefused(
            "start_date",
            "range_too_long",
            f"Ask for at most a year ({ACTIVITY_MAX_DAYS} days) at a time.",
        )
    return ActivityRange(start=start, end=end)


def matches_per_day(account: "_User", start: date, end: date) -> "Iterable[DayCount]":
    """The counted matches of ``account``'s Player on each day it played
    from ``start`` to ``end``, both included, oldest day first.

    A day with no counted match has no row, and an Account with no Player
    has none at all. The day is ``played_on`` as recorded, never a day
    worked out from ``played_at``. One query, however many matches. An
    Account has one Player, who is in a match once, so the join repeats no
    match.
    """
    return (
        Match.objects.counted()
        .filter(participants__player__account=account, played_on__range=(start, end))
        .values("played_on")
        .annotate(matches_played=Count("pk"))
        .order_by("played_on")
    )


# The summary's minimums: under one, a part shows plain counts only.
CLOSE_GAMES_MINIMUM = 5
COMEBACKS_MINIMUM = 5
DECIDING_GAMES_MINIMUM = 5
POINTS_MINIMUM = 5
STREAKS_MINIMUM = 3
VARIETY_MINIMUM = 3
# A close game is one its winner won by at most this many points.
CLOSE_GAME_MARGIN = 2


class ShownState(StrEnum):
    """How much a summary part has to show."""

    EMPTY = "empty"
    SPARSE = "sparse"
    READY = "ready"


class MatchResult(StrEnum):
    """A counted match's result from the player's side (``Outcome``)."""

    WIN = Outcome.WIN.value
    LOSS = Outcome.LOSS.value
    NEITHER = Outcome.NEITHER.value


@dataclass(frozen=True, slots=True)
class Shown:
    """A part's state for ``count`` against its ``minimum``."""

    state: ShownState
    minimum: int
    needed: int

    @classmethod
    def of(cls, count: int, minimum: int) -> "Shown":
        if not count:
            state = ShownState.EMPTY
        elif count < minimum:
            state = ShownState.SPARSE
        else:
            state = ShownState.READY
        return cls(state=state, minimum=minimum, needed=max(minimum - count, 0))

    @property
    def ready(self) -> bool:
        return self.state == ShownState.READY


@dataclass(frozen=True, slots=True)
class OwnMatch:
    """One counted match, from the player's side.

    ``lost_game_one`` and ``deciding_game`` are for a best of 3 or 5 only.
    ``deciding_game`` is the result of the last game the match can have,
    when the games before it were level, else None.
    """

    code: str
    format: MatchFormat
    played_on: date
    result: MatchResult
    points_won: int
    points_lost: int
    close_won: int
    close_lost: int
    lost_game_one: bool
    deciding_game: MatchResult | None


@dataclass(frozen=True, slots=True)
class CloseGames:
    state: ShownState
    minimum: int
    needed: int
    won: int
    lost: int
    share: float | None


@dataclass(frozen=True, slots=True)
class Comebacks:
    """Wins (``won``) out of the matches with game 1 lost (``matches_count``)."""

    state: ShownState
    minimum: int
    needed: int
    won: int
    matches_count: int
    share: float | None


@dataclass(frozen=True, slots=True)
class DecidingGames:
    state: ShownState
    minimum: int
    needed: int
    won: int
    lost: int
    share: float | None


@dataclass(frozen=True, slots=True)
class Points:
    state: ShownState
    minimum: int
    needed: int
    won: int
    lost: int
    share: float | None


@dataclass(frozen=True, slots=True)
class Streaks:
    state: ShownState
    minimum: int
    needed: int
    current_result: MatchResult | None
    current_length: int
    best_win: int


@dataclass(frozen=True, slots=True)
class Variety:
    state: ShownState
    minimum: int
    needed: int
    partners: int | None
    opponents: int


@dataclass(frozen=True, slots=True)
class InsightsSummary:
    """A player's summary in one match format."""

    format: MatchFormat
    matches: list[OwnMatch]
    close_games: CloseGames
    comebacks: Comebacks
    deciding_games: DecidingGames
    points: Points
    streaks: Streaks
    variety: Variety


def _share(won: int, lost: int, shown: Shown) -> float | None:
    """The won fraction, only for a part that is ready and has a total."""
    if not shown.ready or not won + lost:
        return None
    return won / (won + lost)


def _close_won(team: Team) -> Q:
    """A game of a Match Participant row's match that ``team`` won closely."""
    own, other = (
        ("team_a_score", "team_b_score")
        if team == Team.A
        else ("team_b_score", "team_a_score")
    )
    other_score = F(f"match__games__{other}")
    return Q(
        **{
            f"match__games__{own}__gt": other_score,
            f"match__games__{own}__lte": other_score + CLOSE_GAME_MARGIN,
        }
    )


def _numbered_game_won(team: Team, number: int | F) -> Q:
    """The game ``number`` of a Match Participant row's match, won by ``team``.

    Never a game of a best of 1.
    """
    own, other = (
        ("team_a_score", "team_b_score")
        if team == Team.A
        else ("team_b_score", "team_a_score")
    )
    return Q(
        **{
            "match__best_of__gt": 1,
            "match__games__game_number": number,
            f"match__games__{own}__gt": F(f"match__games__{other}"),
        }
    )


def _deciding_game(
    games_won: int, games_lost: int, *, won_last: bool, lost_last: bool
) -> MatchResult | None:
    """The deciding game's result, or None for a match without one.

    ``won_last`` and ``lost_last`` are about the last game the match can
    have. Taking that game off the games won and lost must leave them level.
    """
    if won_last and games_won - games_lost == 1:
        return MatchResult.WIN
    if lost_last and games_lost - games_won == 1:
        return MatchResult.LOSS
    return None


def streak_lengths(results: list[MatchResult]) -> tuple[MatchResult | None, int, int]:
    """The current run (result and length) and the longest run of wins.

    A match that is neither a win nor a loss ends a run and starts none.
    """
    best_win = run = 0
    for index, result in enumerate(results):
        if result == MatchResult.NEITHER:
            run = 0
        elif index and results[index - 1] == result:
            run += 1
        else:
            run = 1
        if result == MatchResult.WIN:
            best_win = max(best_win, run)
    if not results or results[-1] == MatchResult.NEITHER:
        return None, 0, best_win
    return results[-1], run, best_win


def others_in_matches(account: "_User", which: Q) -> "QuerySet[MatchParticipant]":
    """The other players' rows in the counted matches that ``which`` selects.

    ``which`` filters Matches by their own columns. Each row carries
    ``subject_team``, the team of ``account``'s Player in that match.
    """
    subject_team = MatchParticipant.objects.filter(
        match=OuterRef("match"), player__account=account
    ).values("team")[:1]
    counted = Match.objects.counted().filter(
        which, participants__player__account=account
    )
    return (
        MatchParticipant.objects.filter(match__in=counted)
        .exclude(player__account=account)
        .annotate(subject_team=Subquery(subject_team))
    )


def _variety(account: "_User", match_format: MatchFormat) -> tuple[int, int]:
    """Distinct teammates and opponents over the counted matches. One query."""
    found = others_in_matches(account, Q(format=match_format)).aggregate(
        partners=Count("player", distinct=True, filter=Q(team=F("subject_team"))),
        opponents=Count("player", distinct=True, filter=~Q(team=F("subject_team"))),
    )
    return found["partners"], found["opponents"]


def own_matches(account: "_User", which: Q) -> list[OwnMatch]:
    """``account``'s Player's counted matches that ``which`` selects.

    ``which`` filters Match Participant rows, by columns of their match
    only. Matches are in the ledger's order of play: by date, then within a
    day untimed before timed and by the time played, then sequence, then
    OPEN Code. One query, however many matches.
    """
    # The last game the match can have: game 3 of a best of 3.
    last = F("match__best_of")
    # One row per participation: the games join cannot repeat a match.
    rows = (
        MatchParticipant.objects.filter(
            which, player__account=account, match__in=Match.objects.counted()
        )
        .values("pk", "team", "match__public_code", "match__format", "match__played_on")
        .annotate(
            a_points=Sum("match__games__team_a_score"),
            b_points=Sum("match__games__team_b_score"),
            a_close=Count("match__games", filter=_close_won(Team.A)),
            b_close=Count("match__games", filter=_close_won(Team.B)),
            a_first=Count("match__games", filter=_numbered_game_won(Team.A, 1)),
            b_first=Count("match__games", filter=_numbered_game_won(Team.B, 1)),
            a_last=Count("match__games", filter=_numbered_game_won(Team.A, last)),
            b_last=Count("match__games", filter=_numbered_game_won(Team.B, last)),
            **games_won(),
        )
        # The ledger's order of play, as the engine's ``ledger_order``:
        # date, untimed before timed then the instant played (stored in
        # UTC), sequence, then the OPEN Code (the engine's match id).
        .order_by(
            "match__played_on",
            F("match__played_at").asc(nulls_first=True),
            "match__sequence",
            "match__public_code",
        )
    )
    matches: list[OwnMatch] = []
    for row in rows:
        on_a = row["team"] == Team.A
        a_points, b_points = row["a_points"] or 0, row["b_points"] or 0
        a_close, b_close = row["a_close"], row["b_close"]
        # The type checker cannot see the names games_won() adds.
        games = cast("Mapping[str, int]", row)
        a_games, b_games = games["a_games"], games["b_games"]
        a_last, b_last = row["a_last"], row["b_last"]
        matches.append(
            OwnMatch(
                code=row["match__public_code"],
                format=MatchFormat(row["match__format"]),
                played_on=row["match__played_on"],
                result=MatchResult(outcome(row).value),
                points_won=a_points if on_a else b_points,
                points_lost=b_points if on_a else a_points,
                close_won=a_close if on_a else b_close,
                close_lost=b_close if on_a else a_close,
                lost_game_one=bool(row["b_first"] if on_a else row["a_first"]),
                deciding_game=_deciding_game(
                    a_games if on_a else b_games,
                    b_games if on_a else a_games,
                    won_last=bool(a_last if on_a else b_last),
                    lost_last=bool(b_last if on_a else a_last),
                ),
            )
        )
    return matches


def insights_summary(account: "_User", match_format: MatchFormat) -> InsightsSummary:
    """``account``'s Player's summary over its counted matches in ``match_format``.

    A doubles match of any rating format counts under doubles. Matches are
    in the ledger's order of play (``own_matches``), and streaks follow it.
    An Account with no Player, or no match, gets every part empty. Two
    queries, however many matches; one when there is no match.
    """
    matches = own_matches(account, Q(match__format=match_format))
    close_won = sum(m.close_won for m in matches)
    close_lost = sum(m.close_lost for m in matches)
    behind = [m for m in matches if m.lost_game_one]
    comebacks_won = sum(m.result == MatchResult.WIN for m in behind)
    deciding_won = sum(m.deciding_game == MatchResult.WIN for m in matches)
    deciding_lost = sum(m.deciding_game == MatchResult.LOSS for m in matches)
    partners, opponents = _variety(account, match_format) if matches else (0, 0)

    played = len(matches)
    close = Shown.of(close_won + close_lost, CLOSE_GAMES_MINIMUM)
    comebacks = Shown.of(len(behind), COMEBACKS_MINIMUM)
    deciding = Shown.of(deciding_won + deciding_lost, DECIDING_GAMES_MINIMUM)
    points = Shown.of(played, POINTS_MINIMUM)
    streaks = Shown.of(played, STREAKS_MINIMUM)
    variety = Shown.of(played, VARIETY_MINIMUM)
    points_won = sum(m.points_won for m in matches)
    points_lost = sum(m.points_lost for m in matches)
    current, length, best_win = streak_lengths([m.result for m in matches])
    return InsightsSummary(
        format=match_format,
        matches=matches,
        close_games=CloseGames(
            state=close.state,
            minimum=close.minimum,
            needed=close.needed,
            won=close_won,
            lost=close_lost,
            share=_share(close_won, close_lost, close),
        ),
        comebacks=Comebacks(
            state=comebacks.state,
            minimum=comebacks.minimum,
            needed=comebacks.needed,
            won=comebacks_won,
            matches_count=len(behind),
            share=_share(comebacks_won, len(behind) - comebacks_won, comebacks),
        ),
        deciding_games=DecidingGames(
            state=deciding.state,
            minimum=deciding.minimum,
            needed=deciding.needed,
            won=deciding_won,
            lost=deciding_lost,
            share=_share(deciding_won, deciding_lost, deciding),
        ),
        points=Points(
            state=points.state,
            minimum=points.minimum,
            needed=points.needed,
            won=points_won,
            lost=points_lost,
            share=_share(points_won, points_lost, points),
        ),
        streaks=Streaks(
            state=streaks.state,
            minimum=streaks.minimum,
            needed=streaks.needed,
            current_result=current,
            current_length=length,
            best_win=best_win,
        ),
        variety=Variety(
            state=variety.state,
            minimum=variety.minimum,
            needed=variety.needed,
            partners=None if match_format == MatchFormat.SINGLES else partners,
            opponents=opponents,
        ),
    )
