"""The change a match made to a player's rating (#465, #702, #787).

``list_my_matches`` shows, next to each of the signed-in player's
matches, the change that match made to their rating (ADR 0101).
``list_player_matches`` shows, next to each match of any player's list,
the change it made to the listed player's rating (ADR 0156). ``get_match``
shows the viewer's own with the reason for it (#500, #501), through
``apps.ratings.explanations``.

The value is the engine's, never computed (hard rule 2): the player's own
``delta`` in the match's current ``MatchUpdate`` row (ADR 0166). It is the
row in ``singles`` for a singles match and in overall ``doubles`` for every
doubles match, plain, mixed, men's, or women's (the owner's decision on PR
#495). A category doubles match also has a row in its category stat (not an
official rating, ADR 0103), which is never read here.

Every replay replaces the rows, so a past match's change can move, and a
match only a replay rated has one. The rating history keeps the delta of
the live update instead, as the record of what OPEN showed then, so the
two can differ.

A match shows no change unless it counts now (``Match.objects.counted()``):
the row of a match that was disputed, voided, or held stays until the next
replay. A counted match with no row in its format shows none either: no
live update or replay has rated it yet, or the engine did not count it. On
another player's list, neither does a match with another player whose
ratings the viewer may not see, since their Account is inactive
(``others_with_hidden_ratings``).

One query for a whole page, however many matches it holds.
"""

from collections.abc import Collection
from dataclasses import dataclass
from typing import TYPE_CHECKING

from django.db.models import Exists, F, QuerySet

from apps.matches.models import Match, MatchParticipant
from apps.players.models import Player
from apps.ratings.peaks import own_value
from apps.ratings.stats import others_with_hidden_ratings

if TYPE_CHECKING:
    from django.contrib.auth.models import _User


@dataclass(frozen=True, slots=True)
class MatchRatingChange:
    """The engine's change of one player's rating for one match.

    ``provisional`` is True until a replay has rated the match.
    """

    delta: float
    provisional: bool


def viewer_rating_changes(
    viewer: "_User", match_ids: Collection[int]
) -> dict[int, MatchRatingChange]:
    """The viewer's change for each of ``match_ids`` that has one, keyed by
    the Match's row id. Only of the viewer's own Player."""
    if not match_ids:
        return {}
    return _by_match(_own_rows(match_ids).filter(player__account_id=viewer.pk))


def player_rating_changes(
    player: Player, viewer: "_User", match_ids: Collection[int]
) -> dict[int, MatchRatingChange]:
    """``player``'s change for each of ``match_ids`` that has one ``viewer``
    may see, keyed by the Match's row id.

    Only of ``player``, never of ``viewer``. The player sees every one.
    Another Account sees none for a Match with another player whose ratings
    it may not see. The caller has already checked that ``viewer`` may see
    the player's match list and rating history.
    """
    if not match_ids:
        return {}
    rows = _own_rows(match_ids).filter(player=player)
    if viewer.pk != player.account_id:
        rows = rows.exclude(Exists(others_with_hidden_ratings(player, viewer)))
    return _by_match(rows)


def _own_rows(match_ids: Collection[int]) -> QuerySet[MatchParticipant]:
    """Every participation in one of ``match_ids`` that counts now and has
    an update row in its base format.

    ``singles`` and ``doubles`` name the same match and rating formats, so
    this is never a category row. One row at most for each participation: a
    unique constraint allows one update per Match and format.
    """
    return MatchParticipant.objects.filter(
        match__in=Match.objects.counted().filter(pk__in=match_ids),
        match__rating_updates__rating_format=F("match__format"),
    )


def _by_match(rows: QuerySet[MatchParticipant]) -> dict[int, MatchRatingChange]:
    """One player's ``rows`` by Match. Only their own delta leaves the
    database, never another player's values."""
    return {
        match_id: MatchRatingChange(delta=delta, provisional=replay_id is None)
        for match_id, delta, replay_id in rows.annotate(
            own_delta=own_value("delta")
        ).values_list("match_id", "own_delta", "match__rating_updates__replay")
        if delta is not None
    }
