"""A player's partner records, head-to-head records (issue #56), and the
records against every opponent (issue #783).

All count only the matches that count toward ratings
(``Match.objects.counted()``). The team that won more games won; a match
with equal games won, or no game, counts as played but is neither a win
nor a loss, as in ``apps.ratings.stats``. Every record is a plain count of
stored game scores. Nothing here is rating math (hard rule 2).

None is split by doubles category. A category (mixed, men's, women's)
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

``opponent_records()`` gives those same three records against every
opponent, with the date they last met. Opponents hidden from the viewer
are merged into one last item, as partners are. There a match with two
hidden opponents counts once, or a win would count twice. The item has no
date: a date would point at one match of one hidden player.

For the player's own answer only, ``partner_records()`` also compares
their results with each named partner with what the engine expected (issue
#732): ``Performance`` over the matches they played together, from
``own_stored_matches()``. It is about the team, never the partner, and
never changes the order. The merged item has none.

Each takes one query, however many matches the player has, and the
comparison takes one more. Who may see them is the caller's rule:
``apps.ratings.api`` for partner records and a head-to-head,
``apps.insights.opponents`` for ``opponent_records()``.
"""

from collections import Counter
from dataclasses import dataclass
from typing import TYPE_CHECKING, cast

from django.db.models import Exists, F, OuterRef, Subquery

from apps.matches.models import Match, MatchFormat, MatchParticipant
from apps.matches.schemas import (
    INACTIVE_PLAYER_NAME,
    hidden_from,
    hidden_player_name,
)
from apps.players.models import Player
from apps.ratings.own_matches import own_stored_matches
from apps.ratings.performance import MatchPerformance, Performance, match_performance
from apps.ratings.stats import Outcome, games_won, outcome

if TYPE_CHECKING:
    from datetime import date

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
    merged item of hidden partners.

    ``versus_expected`` compares their matches together with what the engine
    expected. It is None on the merged item, and when not asked for."""

    code: str | None
    display_name: str
    record: RecordCounts
    versus_expected: Performance | None = None


@dataclass(frozen=True, slots=True)
class HeadToHead:
    """A player's record against one opponent."""

    overall: RecordCounts = RecordCounts()
    singles: RecordCounts = RecordCounts()
    doubles: RecordCounts = RecordCounts()

    def plus(self, match_format: str, result: Outcome) -> "HeadToHead":
        """This record with one more match of ``result`` in ``match_format``."""
        in_singles = match_format == MatchFormat.SINGLES
        return HeadToHead(
            overall=self.overall.plus(result),
            singles=self.singles.plus(result) if in_singles else self.singles,
            doubles=self.doubles if in_singles else self.doubles.plus(result),
        )


@dataclass(frozen=True, slots=True)
class OpponentRecord:
    """A player's record against one opponent, and the date they last met.

    ``code`` and ``last_met_on`` are None for the one merged item of hidden
    opponents."""

    code: str | None
    display_name: str
    record: HeadToHead
    last_met_on: "date | None"


def _merged_name(names: set[str]) -> str:
    """The name of a merged item: the one its hidden players all share, else
    the one true of them all (ADR 0139)."""
    (name, *others) = names
    return INACTIVE_PLAYER_NAME if others else name


def partner_records(
    player: Player, viewer: "_User", *, versus_expected: bool = False
) -> list[PartnerRecord]:
    """``player``'s record with each partner, as ``viewer`` may see them.

    One item per teammate across ``player``'s counted doubles matches,
    ordered by matches played (most first), then wins (most first), then
    the partner's OPEN Code. Every partner hidden from ``viewer`` is
    merged into one item with no code, last.

    ``versus_expected`` adds the comparison to each named partner, with one
    more query. Ask for it only when ``viewer`` is ``player``'s own Account.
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
            "match__public_code",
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
    # The partner shown in each match, by the match's code: a doubles match
    # has one.
    partner_in: dict[str, str] = {}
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
        partner_in[row["match__public_code"]] = code

    compared = _versus_expected(player, viewer, partner_in) if versus_expected else {}
    found = [
        PartnerRecord(
            code=code,
            display_name=name,
            record=counts,
            versus_expected=compared.get(code),
        )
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
        found.append(
            PartnerRecord(
                code=None, display_name=_merged_name(hidden_names), record=hidden
            )
        )
    return found


def _versus_expected(
    player: Player, viewer: "_User", partner_in: dict[str, str]
) -> dict[str, Performance]:
    """The comparison for each partner in ``partner_in``, which gives the
    partner's code by the code of each match ``player`` played with them.

    A match is left out when it is in ``partner_in`` and has nothing to
    compare, so the two counts add up to the partner's matches played even
    when a match starts or stops counting between the two queries.
    """
    played = Counter(partner_in.values())
    matches: dict[str, list[MatchPerformance]] = {code: [] for code in played}
    for match in own_stored_matches(player, viewer, MatchFormat.DOUBLES).matches:
        partner = partner_in.get(match.code)
        if partner is not None:
            matches[partner].append(match_performance(match))
    return {
        code: Performance(matches=found, left_out=played[code] - len(found))
        for code, found in matches.items()
    }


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
    record = HeadToHead()
    for row in rows:
        record = record.plus(row["match__format"], outcome(row))
    return record


def opponent_records(player: Player, viewer: "_User") -> list[OpponentRecord]:
    """``player``'s record against each opponent, as ``viewer`` may see them.

    One item per player met on the other team across ``player``'s counted
    matches, with the numbers ``head_to_head()`` gives. Ordered by matches
    played (most first), then the date last met (newest first), then the
    opponent's OPEN Code: never by result. Every opponent hidden from
    ``viewer`` is merged into one item with no code and no date, last.
    """
    own_team = MatchParticipant.objects.filter(
        match=OuterRef("match"), player=player
    ).values("team")[:1]
    matches = Match.objects.counted().filter(participants__player=player)
    # One row per opponent participation: the games join cannot repeat it.
    rows = (
        MatchParticipant.objects.filter(match__in=matches)
        .annotate(own_team=Subquery(own_team))
        .exclude(team=F("own_team"))
        .values(
            "pk",
            "match_id",
            "match__format",
            "match__played_on",
            "own_team",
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
    shown: dict[str, OpponentRecord] = {}
    # By match, so that one with two hidden opponents counts once.
    hidden: dict[int, tuple[str, Outcome]] = {}
    hidden_names: set[str] = set()
    for row in rows:
        # The row is the opponent's: the result is read from the player's team.
        result = outcome({**row, "team": row["own_team"]})
        match_format = row["match__format"]
        if hidden_from(
            account_id=row["player__account_id"],
            account_active=row["player__account__is_active"],
            viewer=viewer,
        ):
            hidden[row["match_id"]] = (match_format, result)
            hidden_names.add(hidden_player_name(row["player__account__email"]))
            continue
        code = row["player__public_code"]
        played_on = row["match__played_on"]
        before = shown.get(code)
        last_met_on = before.last_met_on if before else None
        shown[code] = OpponentRecord(
            code=code,
            display_name=row["player__display_name"],
            record=(before.record if before else HeadToHead()).plus(
                match_format, result
            ),
            last_met_on=max(last_met_on or played_on, played_on),
        )

    found = [shown[code] for code in sorted(shown)]
    # A reversed sort is still stable, so ties stay in the codes' order.
    found.sort(
        key=lambda item: (
            item.record.overall.matches_played,
            cast("date", item.last_met_on),
        ),
        reverse=True,
    )
    if hidden:
        merged = HeadToHead()
        for match_format, result in hidden.values():
            merged = merged.plus(match_format, result)
        found.append(
            OpponentRecord(
                code=None,
                display_name=_merged_name(hidden_names),
                record=merged,
                last_met_on=None,
            )
        )
    return found
