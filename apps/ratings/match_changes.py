"""The change a match made to a player's rating (#465, #787).

``list_my_matches`` shows, next to each of the signed-in player's
matches, the change that match made to their rating (ADR 0101), and
``get_match`` shows it on one match the player played in (#500).
``list_player_matches`` shows, next to each match of any player's list,
the change it made to the listed player's rating (ADR 0156). The value
is read from the stored rating history, never computed (hard rule 2): it
is that player's own ``live_update`` row for that match in ``singles``
for a singles match and in overall ``doubles`` for every doubles match,
plain, mixed, men's, or women's (the owner's decision on PR #495): the
row ``list_player_rating_history`` shows the player with that match's
code and its ``delta``. A category doubles match also writes a row in
its category stat (not an official rating, ADR 0103); that row is not this
one, and when overall ``doubles`` has no live update row naming the
match, the match shows no change, even if its category has one.

A match shows no change unless it counts now (``Match.objects.counted()``):
a pending, disputed, voided, or held match does not change the rating,
even when a live update rated it before it stopped counting. A counted
match with no live update row for the player in its format (not applied
yet, or rated only by a replay, whose rows name no match) shows none
either. On another player's list, neither does a match with another
player whose ratings the viewer may not see, since their Account is
inactive (``others_with_hidden_ratings``).

One query for a whole page, however many matches it holds.
"""

from collections.abc import Collection
from typing import TYPE_CHECKING

from django.db.models import Exists, F, QuerySet

from apps.matches.models import Match
from apps.players.models import Player
from apps.ratings.models import RatingChangeKind, RatingHistory
from apps.ratings.stats import others_with_hidden_ratings

if TYPE_CHECKING:
    from django.contrib.auth.models import _User


def viewer_rating_changes(
    viewer: "_User", match_ids: Collection[int]
) -> dict[int, RatingHistory]:
    """The viewer's live update row for each of ``match_ids`` that has one,
    keyed by the Match's row id. Only rows of the viewer's own Player."""
    if not match_ids:
        return {}
    return _by_match(_change_rows(match_ids).filter(player__account_id=viewer.pk))


def player_rating_changes(
    player: Player, viewer: "_User", match_ids: Collection[int]
) -> dict[int, RatingHistory]:
    """``player``'s live update row for each of ``match_ids`` that has one
    ``viewer`` may see, keyed by the Match's row id.

    Only rows of ``player``, never of ``viewer``. The player sees every
    one. Another Account sees none for a Match with another player whose
    ratings it may not see. The caller has already checked that ``viewer``
    may see the player's match list and rating history.
    """
    if not match_ids:
        return {}
    rows = _change_rows(match_ids).filter(player=player)
    if viewer.pk != player.account_id:
        rows = rows.exclude(Exists(others_with_hidden_ratings(player, viewer)))
    return _by_match(rows)


def _change_rows(match_ids: Collection[int]) -> QuerySet[RatingHistory]:
    """Every player's live update rows that are the change of one of
    ``match_ids``.

    In the Match's base format (``singles``, or overall ``doubles`` for
    every doubles Match, whose ``format`` values equal those rating
    formats), with a stored delta, for a Match that counts now.
    """
    counted = Match.objects.counted().filter(pk__in=match_ids).values("pk")
    return RatingHistory.objects.filter(
        kind=RatingChangeKind.LIVE_UPDATE,
        match_id__in=counted,
        rating_format=F("match__format"),
        delta__isnull=False,
    )


def _by_match(rows: QuerySet[RatingHistory]) -> dict[int, RatingHistory]:
    """One player's ``rows`` by Match. A partial unique constraint allows
    one live update row per player, format, and Match, so each Match has
    at most one."""
    return {row.match_id: row for row in rows if row.match_id is not None}
