"""The milestones a player has reached in their own matches (#785).

A milestone is a step in one of four plain counts: matches, wins in a row,
different partners, and different opponents. The counts cover the matches
that count toward ratings (``Match.objects.counted()``), singles and
doubles together, walked in the ledger's order of play. A milestone's date
is the ``played_on`` of the match that reached it.

Nothing is stored: every answer is worked out from the matches that count
at that moment, so a milestone goes away, or moves to a later match, when a
match it rested on stops counting. No rating is read, nothing here is
rating math (hard rule 2), and nothing says who a partner or an opponent is.
"""

from collections import defaultdict
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Final

from django.db.models import F, Q

from apps.insights.personal import (
    MatchResult,
    Shown,
    ShownState,
    others_in_matches,
    own_matches,
)

if TYPE_CHECKING:
    from collections.abc import Mapping
    from datetime import date

    from django.contrib.auth.models import _User

# The first match is a milestone, so there is something to show from it on.
MILESTONES_MINIMUM = 1


class MilestoneKind(StrEnum):
    """What a milestone counts, in the order ties are listed."""

    MATCHES = "matches"
    WIN_STREAK = "win_streak"
    PARTNERS = "partners"
    OPPONENTS = "opponents"


# Every step there is, ascending. Opponents are higher than partners because
# a doubles match brings two.
MILESTONE_STEPS: "Final[Mapping[MilestoneKind, tuple[int, ...]]]" = {
    MilestoneKind.MATCHES: (1, 10, 50, 100),
    MilestoneKind.WIN_STREAK: (3, 5, 10),
    MilestoneKind.PARTNERS: (5, 10, 25),
    MilestoneKind.OPPONENTS: (10, 25, 50),
}


@dataclass(frozen=True, slots=True)
class Milestone:
    """A step the player reached, and the date of the match that reached it."""

    kind: MilestoneKind
    target: int
    reached_on: "date"


@dataclass(frozen=True, slots=True)
class UpcomingMilestone:
    """The next step of one kind. For a run of wins, ``count`` is the run now."""

    kind: MilestoneKind
    target: int
    count: int
    needed: int


@dataclass(frozen=True, slots=True)
class Milestones:
    state: ShownState
    minimum: int
    needed: int
    reached: list[Milestone]
    upcoming: list[UpcomingMilestone]


def _others_by_match(account: "_User") -> "Mapping[str, list[tuple[int, bool]]]":
    """The other players of each counted match, by its OPEN Code. One query.

    Each is the player's row id and whether they were a partner.
    """
    found: defaultdict[str, list[tuple[int, bool]]] = defaultdict(list)
    for code, player, team, subject_team in others_in_matches(account, Q()).values_list(
        "match__public_code", "player_id", "team", F("subject_team")
    ):
        found[code].append((player, team == subject_team))
    return found


def milestones(account: "_User") -> Milestones:
    """``account``'s Player's milestones, and the next one of each kind.

    ``reached`` is newest first, by the match that reached it, then by kind.
    ``upcoming`` is closest first, then by kind, without a kind whose every
    step is reached. A step stays reached when a later match ends the run.
    Two queries, however many matches; one when there is no match. An
    Account with no Player gets the empty answer.
    """
    matches = own_matches(account, Q())
    shown = Shown.of(len(matches), MILESTONES_MINIMUM)
    reached: list[Milestone] = []
    upcoming: list[UpcomingMilestone] = []
    if matches:
        # Looked up by code: a match confirmed since the first query is skipped.
        others = _others_by_match(account)
        counts = dict.fromkeys(MilestoneKind, 0)
        left = {kind: list(MILESTONE_STEPS[kind]) for kind in MilestoneKind}
        met: dict[bool, set[int]] = {True: set(), False: set()}
        by_match: list[list[Milestone]] = []
        for match in matches:
            for player, partner in others.get(match.code, ()):
                met[partner].add(player)
            won = match.result == MatchResult.WIN
            counts = {
                MilestoneKind.MATCHES: counts[MilestoneKind.MATCHES] + 1,
                MilestoneKind.WIN_STREAK: (
                    counts[MilestoneKind.WIN_STREAK] + 1 if won else 0
                ),
                MilestoneKind.PARTNERS: len(met[True]),
                MilestoneKind.OPPONENTS: len(met[False]),
            }
            now: list[Milestone] = []
            for kind, count in counts.items():
                # At least, not equal: a doubles match adds two opponents.
                while left[kind] and count >= left[kind][0]:
                    now.append(Milestone(kind, left[kind].pop(0), match.played_on))
            by_match.append(now)
        reached = [milestone for now in reversed(by_match) for milestone in now]
        upcoming = [
            UpcomingMilestone(kind, steps[0], counts[kind], steps[0] - counts[kind])
            for kind, steps in left.items()
            if steps
        ]
        # A stable sort, so two as close stay in the kinds' order.
        upcoming.sort(key=lambda milestone: milestone.needed)
    return Milestones(
        state=shown.state,
        minimum=shown.minimum,
        needed=shown.needed,
        reached=reached,
        upcoming=upcoming,
    )
