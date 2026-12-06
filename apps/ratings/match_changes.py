"""The change each of the viewer's own matches made to their rating (#465).

``list_my_matches`` shows, next to each of the signed-in player's
matches, the change that match made to their rating (ADR 0101), and
``get_match`` shows it on one match the player played in (#500). The value
is read from the stored rating history, never computed (hard rule 2): it
is the viewer's own ``live_update`` row for that match in ``singles``
for a singles match and in overall ``doubles`` for every doubles match,
plain, mixed, men's, or women's (the owner's decision on PR #495): the
row ``list_player_rating_history`` shows the player with that match's
code and its ``delta``. A category doubles match also writes a row in
its category stat (not an official rating, ADR 0103); that row is not
this one, and when overall ``doubles`` has
no live update row naming the match, the match shows no change, even if
its category has one.

A match shows no change unless it counts now (``Match.objects.counted()``):
a pending, disputed, voided, or held match does not change the rating,
even when a live update rated it before it stopped counting. A counted
match with no live update row for the viewer in its format (not applied
yet, or rated only by a replay, whose rows name no match) shows none
either.

One query for a whole page, however many matches it holds.
"""

from collections.abc import Collection
from typing import TYPE_CHECKING

from django.db.models import F

from apps.matches.models import Match
from apps.ratings.models import RatingChangeKind, RatingHistory

if TYPE_CHECKING:
    from django.contrib.auth.models import _User


def viewer_rating_changes(
    viewer: "_User", match_ids: Collection[int]
) -> dict[int, RatingHistory]:
    """The viewer's live update row for each of ``match_ids`` that has one.

    Keyed by the Match's row id. Only rows of the viewer's own Player, in
    the Match's base format (``singles``, or overall ``doubles`` for every
    doubles Match, whose ``format`` values equal those rating formats),
    with a stored delta, for a Match that counts now. A partial unique constraint allows one live update row per
    player, format, and Match, so each Match has at most one.
    """
    if not match_ids:
        return {}
    counted = Match.objects.counted().filter(pk__in=match_ids).values("pk")
    rows = RatingHistory.objects.filter(
        player__account_id=viewer.pk,
        kind=RatingChangeKind.LIVE_UPDATE,
        match_id__in=counted,
        rating_format=F("match__format"),
        delta__isnull=False,
    )
    return {row.match_id: row for row in rows if row.match_id is not None}
