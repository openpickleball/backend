"""A player's upsets, best wins, and results by rating gap (issue #731).

Read from what the engine stored for each of the player's own counted
matches in one format, through ``apps.ratings.own_matches``. That module
leaves out every match with a player whose rating is hidden, and picks the
overall ``doubles`` row, so nothing here names a doubles category.

Nothing here is rating math (hard rule 2): the chances and the ratings are
the engine's own. The only arithmetic is 1 minus a chance, the difference
of two teams' ratings, and the share of matches won. A rating gap group
only sorts matches by their real ratings. No chance is worked out from it.
The rating of the other team that is sent, and the order of the best wins, use
the ratings as they are shown (ADR 0170), so a gap can look smaller than its
group says.
"""

from dataclasses import dataclass
from typing import TYPE_CHECKING

from apps.insights.personal import Shown, ShownState, won_share
from apps.players.models import Player
from apps.ratings.own_matches import (
    RatedMatch,
    StoredMatch,
    own_stored_matches,
    with_team_ratings,
)
from apps.ratings.stats import Outcome

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

    from apps.matches.models import MatchFormat

# Upsets, for and against together, to be ready.
UPSETS_MINIMUM = 1
# Wins before the best ones are listed.
BEST_WINS_MINIMUM = 3
# Matches in a rating gap group before it has a share.
RATING_GAP_MINIMUM = 5
# An upset is a win by a team with a chance under this.
UPSET_CHANCE = 0.4
# Upsets listed each way, for and against.
UPSETS_LIMIT = 10
BEST_WINS_LIMIT = 5
# Team ratings are compared at this many decimals. It removes float noise only:
# stored ratings have 3 decimals, and the mean of two has 4.
COMPARED_DECIMALS = 6


@dataclass(frozen=True, slots=True)
class RatingGap:
    """A group of matches by the other team's rating minus the player's
    team's. ``gap_from`` or ``gap_to`` is None for an open end."""

    name: str
    gap_from: float | None
    gap_to: float | None


# A group holds its end closest to an even match and not its other end, and
# ``even`` holds neither. So a match is in mirrored groups for the two teams.
# The steps are in the units of parameter set v2, so look at them again when
# OPEN_ENGINE_PARAMETER_SET changes. Why these: docs/insights/README.md,
# "Highlights".
RATING_GAPS: tuple[RatingGap, ...] = (
    RatingGap("much_lower", None, -0.7),
    RatingGap("lower", -0.7, -0.25),
    RatingGap("even", -0.25, 0.25),
    RatingGap("higher", 0.25, 0.7),
    RatingGap("much_higher", 0.7, None),
)


@dataclass(frozen=True, slots=True)
class Upsets:
    """``won`` and ``lost`` are newest first and limited. The counts are not."""

    state: ShownState
    minimum: int
    needed: int
    won_count: int
    lost_count: int
    matches_left_out: int
    won: list[RatedMatch]
    lost: list[RatedMatch]


@dataclass(frozen=True, slots=True)
class BestWins:
    state: ShownState
    minimum: int
    needed: int
    wins_count: int
    matches: list[RatedMatch]


@dataclass(frozen=True, slots=True)
class RatingGapResults:
    name: str
    gap_from: float | None
    gap_to: float | None
    state: ShownState
    minimum: int
    needed: int
    matches_count: int
    won: int
    lost: int
    share: float | None
    provisional: bool


@dataclass(frozen=True, slots=True)
class Highlights:
    """A player's highlights in one match format."""

    format: "MatchFormat"
    matches_compared: int
    matches_left_out: int
    upsets: Upsets
    best_wins: BestWins
    rating_gaps: list[RatingGapResults]


def rating_gap(difference: float) -> RatingGap:
    """The group of a match with ``difference`` between the teams' ratings."""
    if difference < 0:
        return next(
            gap for gap in RATING_GAPS if gap.gap_to is None or difference <= gap.gap_to
        )
    return next(
        gap
        for gap in reversed(RATING_GAPS)
        if gap.gap_from is None or difference >= gap.gap_from
    )


def _is_upset(match: StoredMatch) -> bool:
    """Whether the winning team had under a 40 percent chance."""
    if match.win_chance is None or match.result == Outcome.NEITHER:
        return False
    winners = match.win_chance if match.result == Outcome.WIN else 1 - match.win_chance
    return winners < UPSET_CHANCE


def _upsets(newest_first: list[RatedMatch], left_out: int) -> Upsets:
    found = [match for match in newest_first if _is_upset(match.stored)]
    won = [match for match in found if match.stored.result == Outcome.WIN]
    lost = [match for match in found if match.stored.result == Outcome.LOSS]
    shown = Shown.of(len(found), UPSETS_MINIMUM)
    return Upsets(
        state=shown.state,
        minimum=shown.minimum,
        needed=shown.needed,
        won_count=len(won),
        lost_count=len(lost),
        matches_left_out=left_out
        + sum(match.stored.win_chance is None for match in newest_first),
        won=won[:UPSETS_LIMIT],
        lost=lost[:UPSETS_LIMIT],
    )


def _best_wins(newest_first: list[RatedMatch]) -> BestWins:
    wins = [match for match in newest_first if match.stored.result == Outcome.WIN]
    shown = Shown.of(len(wins), BEST_WINS_MINIMUM)
    # By the rating that is sent, so the list is in order as people see it. The
    # sort keeps the order of equal ratings, so the newest comes first.
    best = sorted(
        wins,
        key=lambda match: round(match.opposing_team.shown_rating, COMPARED_DECIMALS),
        reverse=True,
    )
    return BestWins(
        state=shown.state,
        minimum=shown.minimum,
        needed=shown.needed,
        wins_count=len(wins),
        matches=best[:BEST_WINS_LIMIT] if shown.ready else [],
    )


def _gap_results(gap: RatingGap, matches: list[RatedMatch]) -> RatingGapResults:
    won = sum(match.stored.result == Outcome.WIN for match in matches)
    lost = sum(match.stored.result == Outcome.LOSS for match in matches)
    shown = Shown.of(len(matches), RATING_GAP_MINIMUM)
    return RatingGapResults(
        name=gap.name,
        gap_from=gap.gap_from,
        gap_to=gap.gap_to,
        state=shown.state,
        minimum=shown.minimum,
        needed=shown.needed,
        matches_count=len(matches),
        won=won,
        lost=lost,
        share=won_share(won, lost, shown),
        provisional=any(match.stored.provisional for match in matches),
    )


def highlights(account: "_User", match_format: "MatchFormat") -> Highlights:
    """``account``'s Player's upsets, best wins, and results by rating gap.

    A doubles match of any rating format counts under doubles. At most
    three queries, however many matches. An Account with no Player, and one
    whose matches have no stored values yet, gets every part empty.
    """
    player = Player.objects.filter(account=account).first()
    matches: list[RatedMatch] = []
    left_out = 0
    if player is not None:
        stored = own_stored_matches(player, account, match_format)
        matches = with_team_ratings(stored.matches)
        left_out = stored.left_out
    newest_first = matches[::-1]
    by_gap: dict[RatingGap, list[RatedMatch]] = {gap: [] for gap in RATING_GAPS}
    for match in matches:
        # The real ratings, like the chance to win: a shown gap is smaller.
        difference = match.opposing_team.rating - match.own_team.rating
        by_gap[rating_gap(round(difference, COMPARED_DECIMALS))].append(match)
    return Highlights(
        format=match_format,
        matches_compared=len(matches),
        matches_left_out=left_out,
        upsets=_upsets(newest_first, left_out),
        best_wins=_best_wins(newest_first),
        rating_gaps=[_gap_results(gap, found) for gap, found in by_gap.items()],
    )
