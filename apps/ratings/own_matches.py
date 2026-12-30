"""A player's own counted matches with what the engine stored for each.

The one read of ``MatchUpdate`` that lists a player's own matches (issue
#731, ADR 0162). ``apps.ratings.performance``, ``apps.ratings.records``,
``apps.insights.highlights``, and ``apps.insights.match_map`` build on
``own_stored_matches()``, and ``apps.ratings.explanations`` on
``own_match()``, which reads one match the same way (issue #501). A
later read of the same values should too, because it is the one place that
applies two rules:

- A doubles match uses its overall ``doubles`` row, whatever its category,
  so nothing read here names a category (ADR 0024).
- A match is only counted, as left out, when it has no row in the format
  (no update has reached it, or the engine did not count it), or when
  another player's ratings are hidden from the viewer
  (``others_with_hidden_ratings``). The stored values, with the public
  engine config, would let the viewer work out a rating they may not look
  up. Never tell which of the reasons it was. ``own_match()`` still gives
  the player their own change for a match with a hidden player.

``apps.ratings.peaks`` (issue #174) is the other read of the rows, and does
not build on this one. A peak counts every match that left the player with a
high enough reliability (#866), also one with a hidden player: leaving it
out would make the peak too low. It returns nothing about the other players.
``apps.ratings.match_changes`` (issue #702) reads only the signed-in player's
own change for each match of a page.

Nothing here is rating math (hard rule 2): the values are the engine's own,
and the only arithmetic is the other team's side of a share or a chance (1
minus team A's) and the plain mean of a team's values. The stored ratings are
the real ones. A rating or a change to send goes through
``apps.ratings.shown`` (#863, ADR 0170), by the parameter set of the match's
update.
"""

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from statistics import fmean
from typing import TYPE_CHECKING, Any

from django.db.models import Exists, F, FilteredRelation, Q

from apps.matches.models import Match, MatchFormat, MatchParticipant, Team
from apps.players.models import Player
from apps.ratings.engine_adapter import PlayerMatchValues
from apps.ratings.match_changes import MatchRatingChange
from apps.ratings.shown import shown_change, shown_rating, update_params_version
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
    real values by OPEN Code: never return it from an API. They are of
    parameter set ``params_version``.
    """

    code: str
    played_on: date
    team: Team
    result: Outcome
    expected_share: float
    actual_share: float
    win_chance: float | None
    provisional: bool
    params_version: str | None
    players: Mapping[str, Mapping[str, float]]

    def own_change(self, code: str) -> float | None:
        """The change to send for the player with ``code``, None when the
        update does not name them."""
        own = self.players.get(code)
        if own is None:
            return None
        return shown_change(
            own["rating_before"],
            own["rating_after"],
            delta=own["delta"],
            params_version=self.params_version,
        )


@dataclass(frozen=True, slots=True)
class StoredMatches:
    """The matches with stored values, in order of play, and how many
    counted matches were left out."""

    matches: list[StoredMatch]
    left_out: int


@dataclass(frozen=True, slots=True)
class TeamRating:
    """The plain means of a team's values for one match.

    ``rating`` is from just before the match: the mean of the real ratings,
    which is what the engine itself compares. ``shown_rating`` is the mean of
    the same ratings as they are shown, the only one to send. ``reliability``
    is from just after the match, because the one before is not stored.
    """

    rating: float
    shown_rating: float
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


@dataclass(frozen=True, slots=True)
class OwnMatch:
    """One counted match, as its player may see it.

    ``change`` is what the match did to the player's own rating, None when
    nothing is stored. ``stored`` is None then too, and when another
    player's ratings are hidden from the viewer.
    """

    change: MatchRatingChange | None
    stored: StoredMatch | None


def own_stored_matches(
    player: Player, viewer: "_User", match_format: MatchFormat, which: Q | None = None
) -> StoredMatches:
    """``player``'s counted matches in ``match_format``, as ``viewer`` may
    see them.

    ``which`` filters Match Participant rows, by columns of their match
    only. The caller has already checked that ``viewer`` may see the
    player's own values. One query, however many matches.
    """
    matches: list[StoredMatch] = []
    left_out = 0
    for row in _counted_rows(player, viewer, match_format, which or Q()):
        stored = None if row["hidden"] else _stored_match(row)
        if stored is None:
            left_out += 1
        else:
            matches.append(stored)
    return StoredMatches(matches=matches, left_out=left_out)


def own_match(player: Player, viewer: "_User", match: Match) -> OwnMatch | None:
    """``player``'s own view of ``match``, None when it does not count now.

    For ``viewer``'s own Player only: the change is there also when another
    player's ratings are hidden. One query decides all of it, so nothing
    that commits meanwhile can make its parts disagree.
    """
    rows = _counted_rows(player, viewer, MatchFormat(match.format), Q(match=match.pk))
    for row in rows:
        stored = _stored_match(row)
        change = None if stored is None else stored.own_change(str(player.public_code))
        if stored is None or change is None:
            return OwnMatch(change=None, stored=None)
        return OwnMatch(
            change=MatchRatingChange(delta=change, provisional=stored.provisional),
            stored=None if row["hidden"] else stored,
        )
    return None


def _counted_rows(
    player: Player, viewer: "_User", match_format: MatchFormat, which: Q
) -> Iterable[Mapping[str, Any]]:
    """``player``'s counted matches in ``match_format`` in order of play,
    each with its update's values, NULL when it has none, and whether
    another player's ratings are ``hidden`` from ``viewer``."""
    # One row per participation, and at most one update row for each: the
    # games join cannot repeat a match.
    return (
        MatchParticipant.objects.filter(
            which,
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
            update_params=update_params_version("update_row"),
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
            "update_params",
            "hidden",
        )
        .annotate(**games_won())
        .order_by(*ORDER_OF_PLAY)
    )


def _stored_match(row: Mapping[str, Any]) -> StoredMatch | None:
    """A ``_counted_rows()`` row from the player's own side, None when the
    match has no update. The caller checks ``hidden``."""
    expected_a, actual_a = row["expected_a"], row["actual_a"]
    chance_a = row["chance_a"]
    if expected_a is None or actual_a is None:
        return None
    team = Team(row["team"])
    on_a = team == Team.A
    return StoredMatch(
        code=row["match__public_code"],
        played_on=row["match__played_on"],
        team=team,
        result=outcome(row),
        expected_share=expected_a if on_a else 1 - expected_a,
        actual_share=actual_a if on_a else 1 - actual_a,
        win_chance=chance_a if on_a or chance_a is None else 1 - chance_a,
        provisional=row["update_replay"] is None,
        params_version=row["update_params"],
        players=row["update_players"],
    )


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


def _team_rating(match: StoredMatch, team: list[MatchPlayer]) -> TeamRating:
    values = [PlayerMatchValues(**match.players[player.code]) for player in team]
    return TeamRating(
        rating=fmean(value.rating_before for value in values),
        shown_rating=fmean(
            shown_rating(value.rating_before, match.params_version) for value in values
        ),
        reliability=fmean(value.reliability_after for value in values),
    )
