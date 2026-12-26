"""A player's own counted matches with what the engine stored for each.

The one read of ``MatchUpdate`` that lists a player's own matches (issue
#731, ADR 0162). ``apps.ratings.performance``, ``apps.ratings.records``,
``apps.insights.highlights``, and ``apps.insights.match_map`` build on it, and
a later read of the same values should too, because it is the one place that
applies two rules:

- A doubles match uses its overall ``doubles`` row, whatever its category,
  so nothing read here names a category (ADR 0024).
- A match is only counted, as left out, when it has no row in the format
  (no update has reached it, or the engine did not count it), or when
  another player's ratings are hidden from the viewer
  (``others_with_hidden_ratings``). The stored values, with the public
  engine config, would let the viewer work out a rating they may not look
  up. Never tell which of the reasons it was.

``apps.ratings.peaks`` (issue #174) is the other read of the rows, and does
not build on this one. A peak counts every match, also one with a hidden
player: leaving it out would make the peak too low. It returns nothing
about the other players.

Nothing here is rating math (hard rule 2): the values are the engine's own,
and the only arithmetic is the other team's side of a share or a chance (1
minus team A's) and the plain mean of a team's stored values.
"""

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from statistics import fmean
from typing import TYPE_CHECKING

from django.db.models import Exists, F, FilteredRelation, Q

from apps.matches.models import Match, MatchFormat, MatchParticipant, Team
from apps.players.models import Player
from apps.ratings.engine_adapter import PlayerMatchValues
from apps.ratings.stats import (
    ORDER_OF_PLAY,
    Outcome,
    games_won,
    others_with_hidden_ratings,
    outcome,
)

if TYPE_CHECKING:
    from django.contrib.auth.models import _User


@dataclass(frozen=True, slots=True)
class StoredMatch:
    """One counted match and what the engine stored for it, from the
    player's side.

    ``win_chance`` is their own team's, None when the engine gave none.
    ``players`` is the stored ``MatchUpdate.players``, with every player's
    values by OPEN Code: never return it from an API.
    """

    code: str
    played_on: date
    team: Team
    result: Outcome
    expected_share: float
    actual_share: float
    win_chance: float | None
    provisional: bool
    players: Mapping[str, Mapping[str, float]]


@dataclass(frozen=True, slots=True)
class StoredMatches:
    """The matches with stored values, in order of play, and how many
    counted matches were left out."""

    matches: list[StoredMatch]
    left_out: int


@dataclass(frozen=True, slots=True)
class TeamRating:
    """The plain means of a team's stored values for one match, or one
    player's own values (``own_rating``).

    ``rating`` is from just before the match: the mean is what the engine
    itself compares. ``reliability`` is from just after it, because the one
    before is not stored.
    """

    rating: float
    reliability: float


@dataclass(frozen=True, slots=True)
class MatchPlayer:
    """A player of a match, as the match list names them."""

    code: str
    display_name: str


@dataclass(frozen=True, slots=True)
class RatedMatch:
    """A stored match with both teams' ratings and the opponents."""

    stored: StoredMatch
    own_team: TeamRating
    opposing_team: TeamRating
    opponents: list[MatchPlayer]


def own_stored_matches(
    player: Player, viewer: "_User", match_format: MatchFormat, which: Q | None = None
) -> StoredMatches:
    """``player``'s counted matches in ``match_format``, as ``viewer`` may
    see them.

    ``which`` filters Match Participant rows, by columns of their match
    only. The caller has already checked that ``viewer`` may see the
    player's own values. One query, however many matches.
    """
    # One row per participation, and at most one update row for each: the
    # games join cannot repeat a match.
    rows = (
        MatchParticipant.objects.filter(
            which or Q(),
            player=player,
            match__in=Match.objects.counted(),
            match__format=match_format,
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
            chance_a=F("update_row__win_probability_a"),
            update_replay=F("update_row__replay"),
            update_players=F("update_row__players"),
            hidden=Exists(others_with_hidden_ratings(player, viewer)),
        )
        .values(
            "pk",
            "team",
            "match__public_code",
            "match__played_on",
            "expected_a",
            "actual_a",
            "chance_a",
            "update_replay",
            "update_players",
            "hidden",
        )
        .annotate(**games_won())
        .order_by(*ORDER_OF_PLAY)
    )
    matches: list[StoredMatch] = []
    left_out = 0
    for row in rows:
        expected_a, actual_a = row["expected_a"], row["actual_a"]
        chance_a = row["chance_a"]
        if row["hidden"] or expected_a is None or actual_a is None:
            left_out += 1
            continue
        team = Team(row["team"])
        on_a = team == Team.A
        matches.append(
            StoredMatch(
                code=row["match__public_code"],
                played_on=row["match__played_on"],
                team=team,
                result=outcome(row),
                expected_share=expected_a if on_a else 1 - expected_a,
                actual_share=actual_a if on_a else 1 - actual_a,
                win_chance=chance_a if on_a or chance_a is None else 1 - chance_a,
                provisional=row["update_replay"] is None,
                players=row["update_players"],
            )
        )
    return StoredMatches(matches=matches, left_out=left_out)


def with_team_ratings(matches: Sequence[StoredMatch]) -> list[RatedMatch]:
    """``matches`` with both teams' ratings and the opponents, in the same
    order.

    One query for all their players, and none when there is no match. A
    match's players never change. Every one of them has a rating the viewer
    may see, since ``own_stored_matches()`` left the other matches out.
    """
    if not matches:
        return []
    # The stored JSON does not say who played on which team.
    teams: dict[str, dict[str, list[MatchPlayer]]] = defaultdict(
        lambda: defaultdict(list)
    )
    for code, team, player_code, display_name in (
        MatchParticipant.objects.filter(
            match__public_code__in=[match.code for match in matches]
        )
        .order_by("pk")
        .values_list(
            "match__public_code",
            "team",
            "player__public_code",
            "player__display_name",
        )
    ):
        teams[code][team].append(
            MatchPlayer(code=player_code, display_name=display_name)
        )
    found: list[RatedMatch] = []
    for match in matches:
        opponents = teams[match.code][Team.B if match.team == Team.A else Team.A]
        found.append(
            RatedMatch(
                stored=match,
                own_team=_team_rating(match, teams[match.code][match.team]),
                opposing_team=_team_rating(match, opponents),
                opponents=opponents,
            )
        )
    return found


def own_rating(match: StoredMatch, player: Player) -> TeamRating:
    """``player``'s own stored values for ``match``, never their team's mean.

    ``match`` is one ``own_stored_matches()`` gave for the same ``player``.
    """
    values = PlayerMatchValues(**match.players[player.public_code])
    return TeamRating(rating=values.rating_before, reliability=values.reliability_after)


def _team_rating(match: StoredMatch, team: list[MatchPlayer]) -> TeamRating:
    values = [PlayerMatchValues(**match.players[player.code]) for player in team]
    return TeamRating(
        rating=fmean(value.rating_before for value in values),
        reliability=fmean(value.reliability_after for value in values),
    )
