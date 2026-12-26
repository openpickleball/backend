"""The change a match made to a player's rating (#465, #702, #787).

``list_my_matches`` shows, next to each of the signed-in player's
matches, the change that match made to their rating (ADR 0101).
``list_player_matches`` shows, next to each match of any player's list,
the change it made to the listed player's rating (ADR 0156). ``get_match``
shows the viewer's own with the reason for it (#500, #501), through
``apps.ratings.explanations``.

The value is the engine's, never computed (hard rule 2). It is the one in
``singles`` for a singles match and in overall ``doubles`` for every doubles
match, plain, mixed, men's, or women's (the owner's decision on PR #495),
never in a category stat (ADR 0103). Where it comes from depends on who
reads it (ADR 0166):

- **The player** gets the newest calculation: their own ``delta`` in the
  match's current ``MatchUpdate`` row. Every replay replaces the rows, so it
  can move, and a match only a replay rated has one.
- **Anyone else**, the player's preview of their own list included, gets
  what the live update stored in the rating history, which never moves. A
  match only a replay rated has none. Never give them the newest
  calculation: its changes all fit together, so they could be added up to
  find the match behind a ``doubles`` peak, whose date ADR 0079 withholds
  because it gives away the players' gender divisions, or subtracted to find
  the one change that is hidden.

A match shows no change unless it counts now (``Match.objects.counted()``):
its rows can still be there after it was disputed, voided, or held. A
counted match with no row for the reader shows none either. For anyone but
the player, neither does a match with another player whose ratings they may
not see, since their Account is inactive (``others_with_hidden_ratings``).

One query for a whole page, however many matches it holds.
"""

from collections.abc import Collection
from dataclasses import dataclass
from typing import TYPE_CHECKING

from django.db.models import Exists, F, QuerySet

from apps.matches.models import Match, MatchParticipant
from apps.players.models import Player
from apps.ratings.models import RatingChangeKind, RatingHistory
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

    Only of ``player``, never of ``viewer``. The player gets what
    ``viewer_rating_changes()`` gives them. Another Account gets only a live
    update's change from the rating history, and none for a Match with
    another player whose ratings it may not see. The caller has already
    checked that ``viewer`` may see the player's match list and rating
    history.
    """
    if viewer.pk == player.account_id:
        return viewer_rating_changes(viewer, match_ids)
    if not match_ids:
        return {}
    # A partial unique constraint allows one live update row per player,
    # format, and Match, so each Match has at most one.
    rows = RatingHistory.objects.filter(
        player=player,
        kind=RatingChangeKind.LIVE_UPDATE,
        match__in=_counted(match_ids),
        rating_format=F("match__format"),
    ).exclude(Exists(others_with_hidden_ratings(player, viewer)))
    return {
        row.match_id: MatchRatingChange(delta=row.delta, provisional=row.provisional)
        for row in rows
        if row.match_id is not None and row.delta is not None
    }


def _counted(match_ids: Collection[int]) -> QuerySet[Match]:
    return Match.objects.counted().filter(pk__in=match_ids)


def _own_rows(match_ids: Collection[int]) -> QuerySet[MatchParticipant]:
    """Every participation in one of ``match_ids`` that counts now and has
    an update row in its base format.

    ``singles`` and ``doubles`` name the same match and rating formats, so
    this is never a category row. One row at most for each participation: a
    unique constraint allows one update per Match and format.
    """
    return MatchParticipant.objects.filter(
        match__in=_counted(match_ids),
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
