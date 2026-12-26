"""A player's matches by the opposing team's rating at the time (issue #786).

Read from what the engine stored for each of the player's own counted
matches in one format, through ``apps.ratings.own_matches``. That module
leaves out every match with a player whose rating is hidden, and picks the
overall ``doubles`` row, so nothing here names a doubles category.

Nothing here is rating math (hard rule 2), and no current rating is read:
each rating is the stored one from just before that match, and an opposing
team's is the plain mean of its players'. Nobody else is named.
"""

from dataclasses import dataclass
from typing import TYPE_CHECKING

from apps.insights.personal import Shown, ShownState
from apps.players.models import Player
from apps.ratings.own_matches import (
    StoredMatch,
    StoredMatches,
    TeamRating,
    own_rating,
    own_stored_matches,
    with_team_ratings,
)

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

    from apps.matches.models import MatchFormat

# Matches with stored ratings before any is listed.
MATCH_MAP_MINIMUM = 5
# Matches listed, the newest ones. The counts hold them all.
MATCH_MAP_LIMIT = 200


@dataclass(frozen=True, slots=True)
class MappedMatch:
    """A match with the opposing team's rating and the player's own."""

    stored: StoredMatch
    opposing_team: TeamRating
    own: TeamRating


@dataclass(frozen=True, slots=True)
class MatchMap:
    """A player's match map in one match format.

    ``matches`` is in order of play and limited. The state and the counts
    are over every counted match, listed or not.
    """

    format: "MatchFormat"
    state: ShownState
    minimum: int
    needed: int
    matches_compared: int
    matches_left_out: int
    older_matches_count: int
    matches: list[MappedMatch]


def match_map(account: "_User", match_format: "MatchFormat") -> MatchMap:
    """``account``'s Player's newest matches, each with the ratings before it.

    A doubles match of any rating format counts under doubles. At most
    three queries, however many matches, and the players are read for the
    listed matches only. An Account with no Player, and one whose matches
    have no stored values yet, gets an empty list.
    """
    player = Player.objects.filter(account=account).first()
    stored = StoredMatches(matches=[], left_out=0)
    if player is not None:
        stored = own_stored_matches(player, account, match_format)
    compared = len(stored.matches)
    shown = Shown.of(compared, MATCH_MAP_MINIMUM)
    matches: list[MappedMatch] = []
    if player is not None and shown.ready:
        matches = [
            MappedMatch(
                stored=match.stored,
                opposing_team=match.opposing_team,
                own=own_rating(match.stored, player),
            )
            for match in with_team_ratings(stored.matches[-MATCH_MAP_LIMIT:])
        ]
    return MatchMap(
        format=match_format,
        state=shown.state,
        minimum=shown.minimum,
        needed=shown.needed,
        matches_compared=compared,
        matches_left_out=stored.left_out,
        older_matches_count=compared - len(matches) if shown.ready else 0,
        matches=matches,
    )
