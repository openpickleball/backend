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
doubles matches. A partner whose Account is inactive shows as a Private
player except to their own Account (``shown_as_private`` in
``apps.matches.schemas``, ADR 0015). Every such partner is merged into
one item, sorted last, so separate items cannot tie matches to the same
private player.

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
from apps.matches.schemas import PRIVATE_PLAYER_NAME, shown_as_private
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
    merged Private player item."""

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
    the partner's OPEN Code. Every partner shown to ``viewer`` as a
    Private player is merged into one item with no code, last.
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
        )
        .annotate(**games_won())
        .order_by()
    )
    shown: dict[str, tuple[str, RecordCounts]] = {}
    private = RecordCounts()
    for row in rows:
        result = outcome(row)
        if shown_as_private(
            account_id=row["player__account_id"],
            account_active=row["player__account__is_active"],
            viewer=viewer,
        ):
            private = private.plus(result)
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
    if private.matches_played:
        found.append(
            PartnerRecord(code=None, display_name=PRIVATE_PLAYER_NAME, record=private)
        )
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
