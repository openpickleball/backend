"""A player's results against what their rating predicted (issue #55, ADR 0162).

For each counted match of the player in one match format, the share of the
points the engine expected their team to win, from the ratings before the
match, and the share it rated the team on. Both are the engine's own, as
``MatchUpdate`` stores them (hard rule 2). The only arithmetic here is the
other team's side of a share (1 minus team A's), the difference of the two,
and the plain mean of the differences (the maintainer's decision on #55).

A doubles match uses its overall ``doubles`` row, whatever its category, so
no answer names a category (ADR 0024). A match is not listed, and only
counted, when it has no row in the format (no update has reached it, or the
engine did not count it), or when another player's ratings are hidden from
the viewer (``others_with_hidden_ratings``): the two shares, with the
public engine config, would let the viewer work out a rating they may not
look up.
"""

from dataclasses import dataclass
from datetime import date
from typing import TYPE_CHECKING

from django.db.models import Exists, F, FilteredRelation, Q

from apps.matches.models import Match, MatchFormat, MatchParticipant, Team
from apps.players.models import Player
from apps.ratings.stats import ORDER_OF_PLAY, others_with_hidden_ratings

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
    rows = (
        MatchParticipant.objects.filter(
            player=player,
            match__in=Match.objects.counted(),
            match__format=match_format,
            match__played_on__range=(start, end),
        )
        .annotate(
            # ``singles`` and ``doubles`` name the same rating formats, so
            # this is never a category row. A left join: no row gives NULLs.
            update_row=FilteredRelation(
                "match__rating_updates",
                condition=Q(match__rating_updates__rating_format=match_format.value),
            ),
            expected_a=F("update_row__expected_a"),
            actual_a=F("update_row__actual_a"),
            update_replay=F("update_row__replay"),
            hidden=Exists(others_with_hidden_ratings(player, viewer)),
        )
        .order_by(*ORDER_OF_PLAY)
        .values_list(
            "team",
            "match__public_code",
            "match__played_on",
            "expected_a",
            "actual_a",
            "update_replay",
            "hidden",
        )
    )
    matches: list[MatchPerformance] = []
    left_out = 0
    for team, code, played_on, expected_a, actual_a, replay, hidden in rows:
        if hidden or expected_a is None or actual_a is None:
            left_out += 1
            continue
        on_a = team == Team.A
        matches.append(
            MatchPerformance(
                code=code,
                played_on=played_on,
                expected_share=expected_a if on_a else 1 - expected_a,
                actual_share=actual_a if on_a else 1 - actual_a,
                provisional=replay is None,
            )
        )
    return Performance(matches=matches, left_out=left_out)
