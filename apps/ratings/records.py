"""A player's partner records and head-to-head records (issue #56).

Both count only the matches that count toward ratings
(``Match.objects.counted()``). The team that won more games won; a match
with equal games won, or no game, counts as played but is neither a win
nor a loss, as in ``apps.ratings.stats``. Every value is a plain count of
stored game scores. Nothing here is rating math (hard rule 2).

Neither is split by doubles category. A category (mixed, men's, women's)
names the players' gender divisions (ADR 0024), so doubles matches of
every rating format count together.

``partner_records()`` lists each teammate across the player's counted
doubles matches. A partner whose Account is inactive shows with no name
or code except to their own Account (``hidden_from`` in
``apps.matches.schemas``, ADR 0015). Every such partner is merged into
one item, sorted last, so separate items cannot tie matches to the same
hidden player. It is named "Deleted player" when every one of their
Accounts was deleted, else "Inactive player", which is true of them all
(ADR 0139).

``head_to_head()`` counts the counted matches where two players were on
opposite teams, from the first player's side: overall, singles, and
overall doubles.

Each takes one query, however many matches the player has. Who may see
them is the caller's rule (``apps.ratings.api``).
"""

from collections import defaultdict
from dataclasses import dataclass
from typing import TYPE_CHECKING

from django.db.models import Exists, OuterRef, Subquery

from apps.matches.models import Match, MatchFormat, MatchParticipant
from apps.matches.schemas import (
    INACTIVE_PLAYER_NAME,
    hidden_from,
    hidden_player_name,
)
from apps.players.models import Player
from apps.ratings.stats import Outcome, games_won, outcome

if TYPE_CHECKING:
    from django.contrib.auth.models import _User


@dataclass(frozen=True, slots=True)
class RecordCounts:
    """Counted matches played, won, and lost."""

    matches_played: int = 0
    wins: int = 0
    losses: int = 0

    def plus(self, result: Outcome) -> "RecordCounts":
        """These counts with one more match of ``result``."""
        return RecordCounts(
            matches_played=self.matches_played + 1,
            wins=self.wins + (result == Outcome.WIN),
            losses=self.losses + (result == Outcome.LOSS),
        )


@dataclass(frozen=True, slots=True)
class PartnerRecord:
    """A player's record with one partner. ``code`` is None for the one
    merged item of hidden partners."""

    code: str | None
    display_name: str
    record: RecordCounts


@dataclass(frozen=True, slots=True)
class HeadToHead:
    """A player's record against one opponent."""

    overall: RecordCounts
    singles: RecordCounts
    doubles: RecordCounts


def partner_records(player: Player, viewer: "_User") -> list[PartnerRecord]:
    """``player``'s record with each partner, as ``viewer`` may see them.

    One item per teammate across ``player``'s counted doubles matches,
    ordered by matches played (most first), then wins (most first), then
    the partner's OPEN Code. Every partner hidden from ``viewer`` is
    merged into one item with no code, last.
    """
    own_team = MatchParticipant.objects.filter(
        match=OuterRef("match"), player=player
    ).values("team")[:1]
    matches = Match.objects.counted().filter(
        participants__player=player, format=MatchFormat.DOUBLES
    )
    # One row per teammate participation: the games join cannot repeat it.
    rows = (
        MatchParticipant.objects.filter(match__in=matches)
        .exclude(player=player)
        .filter(team=Subquery(own_team))
        .values(
            "pk",
            "team",
            "player__public_code",
            "player__display_name",
            "player__account_id",
            "player__account__is_active",
            # Only to tell a deleted Account from an inactive one.
            "player__account__email",
        )
        .annotate(**games_won())
        .order_by()
    )
    shown: dict[str, tuple[str, RecordCounts]] = {}
    hidden = RecordCounts()
    hidden_names: set[str] = set()
    for row in rows:
        result = outcome(row)
        if hidden_from(
            account_id=row["player__account_id"],
            account_active=row["player__account__is_active"],
            viewer=viewer,
        ):
            hidden = hidden.plus(result)
            hidden_names.add(hidden_player_name(row["player__account__email"]))
            continue
        code = row["player__public_code"]
        name, counts = shown.get(code, (row["player__display_name"], RecordCounts()))
        shown[code] = (name, counts.plus(result))

    found = [
        PartnerRecord(code=code, display_name=name, record=counts)
        for code, (name, counts) in shown.items()
    ]
    found.sort(
        key=lambda item: (
            -item.record.matches_played,
            -item.record.wins,
            item.code or "",
        )
    )
    if hidden_names:
        # One name when they all share it, else the one true of them all.
        name = hidden_names.pop() if len(hidden_names) == 1 else INACTIVE_PLAYER_NAME
        found.append(PartnerRecord(code=None, display_name=name, record=hidden))
    return found


def head_to_head(player: Player, opponent: Player) -> HeadToHead:
    """``player``'s record against ``opponent``, from ``player``'s side.

    Counts the counted matches where the two were on opposite teams. A
    doubles match counts under overall doubles whatever its rating format.
    The same player twice gives zero records.
    """
    facing = MatchParticipant.objects.filter(
        match=OuterRef("match"), player=opponent
    ).exclude(team=OuterRef("team"))
    rows = (
        MatchParticipant.objects.filter(
            player=player, match__in=Match.objects.counted()
        )
        .filter(Exists(facing))
        .values("pk", "team", "match__format")
        .annotate(**games_won())
        .order_by()
    )
    by_format: dict[str, RecordCounts] = defaultdict(RecordCounts)
    overall = RecordCounts()
    for row in rows:
        result = outcome(row)
        overall = overall.plus(result)
        match_format = row["match__format"]
        by_format[match_format] = by_format[match_format].plus(result)
    return HeadToHead(
        overall=overall,
        singles=by_format[MatchFormat.SINGLES],
        doubles=by_format[MatchFormat.DOUBLES],
    )
