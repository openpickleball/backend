"""A player's results against what their rating predicted (issue #55, ADR 0162).

For each counted match of the player in one match format, the share of the
points the engine expected their team to win, from the ratings before the
match, and the share it rated the team on. Both are the engine's own, as
``MatchUpdate`` stores them (hard rule 2). The only arithmetic here is the
other team's side of a share (1 minus team A's), the difference of the two,
and the plain mean of the differences (the maintainer's decision on #55).

The matches come from ``own_stored_matches()`` (``apps.ratings.own_matches``),
which picks the overall ``doubles`` row whatever a match's category, and
only counts a match that has nothing to compare or a player whose ratings
are hidden from the viewer. ``apps.ratings.records`` builds the same
``Performance`` for the matches a player played with each partner (#732).
"""

from dataclasses import dataclass
from datetime import date
from typing import TYPE_CHECKING

from django.db.models import Q

from apps.matches.models import MatchFormat
from apps.players.models import Player
from apps.ratings.own_matches import StoredMatch, own_stored_matches

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

# How many compared matches it takes for an average.
PERFORMANCE_MINIMUM = 5


@dataclass(frozen=True, slots=True)
class MatchPerformance:
    """One counted match, from the player's side."""

    code: str
    played_on: date
    expected_share: float
    actual_share: float
    provisional: bool

    @property
    def difference(self) -> float:
        return self.actual_share - self.expected_share


@dataclass(frozen=True, slots=True)
class Performance:
    """The matches compared, in order of play, and how many were left out."""

    matches: list[MatchPerformance]
    left_out: int

    @property
    def needed(self) -> int:
        """How many more matches it takes for an average."""
        return max(PERFORMANCE_MINIMUM - len(self.matches), 0)

    @property
    def average_difference(self) -> float | None:
        """The plain mean of the differences, or None under the minimum."""
        if self.needed:
            return None
        return sum(match.difference for match in self.matches) / len(self.matches)

    @property
    def provisional(self) -> bool:
        """Whether any compared match is not yet from a replay."""
        return any(match.provisional for match in self.matches)


def match_performance(match: StoredMatch) -> MatchPerformance:
    """What ``match`` compares, without the other values stored for it."""
    return MatchPerformance(
        code=match.code,
        played_on=match.played_on,
        expected_share=match.expected_share,
        actual_share=match.actual_share,
        provisional=match.provisional,
    )


def player_performance(
    player: Player,
    viewer: "_User",
    match_format: MatchFormat,
    start: date,
    end: date,
) -> Performance:
    """``player``'s counted matches in ``match_format`` played from ``start``
    to ``end``, both included, as ``viewer`` may see them.

    The caller has already checked that ``viewer`` may see the player's
    performance. One query, however many matches.
    """
    stored = own_stored_matches(
        player, viewer, match_format, Q(match__played_on__range=(start, end))
    )
    return Performance(
        matches=[match_performance(match) for match in stored.matches],
        left_out=stored.left_out,
    )
