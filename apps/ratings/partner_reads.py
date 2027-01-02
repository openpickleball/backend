"""How the partner rating reads (#83) find players and load ratings.

A partner names players by OPEN Code, or by its own platform player IDs
for one Organizer that owns or granted the application (owner's decision
on #83). A player is shown only when
``apps.players.sharing.ratings_shared_with_partners`` allows it: the
partner sharing rule (an active Account and a birth year and month). A
player aged 13 to 17 is shown like an adult (ADR 0123), and the stored,
deprecated rating visibility values are not read: every signed-in
Account sees ratings (ADR 0097), so a partner never sees more. Any other
player is answered exactly like an unknown one.

The batch runs at most one query for the codes, one for the platform
player IDs, and one for the ratings, whatever the number of values and
whichever players are shown, so its query count depends only on the
request's shape. With ``include_peaks`` it runs one more, for the peak
ratings (#174, ADR 0079), under the same rule and also when no player is
shown. A partner gets no date of a peak: the window is enough to check a
division. Ratings are sent as ``apps.ratings.shown`` gives them (ADR 0170).

Only the ``SHARED_KEYS`` formats (singles and doubles) are read, in SQL:
a doubles category names the player's gender division, which no
rating read may give a partner (ADR 0024, ADR 0009), as player search limits other
viewers to the same keys.
"""

from collections import defaultdict
from collections.abc import Sequence
from typing import TYPE_CHECKING

from django.conf import settings
from django.db.models import QuerySet

from apps.clubs.models import Organizer
from apps.matches.models import RatingFormat
from apps.matches.permissions import organizers_acting_for
from apps.platform_links.services import players_for_platform_player_ids
from apps.players.models import Player
from apps.players.sharing import ratings_shared_with_partners
from apps.public_ids.codes import CodeType, normalize
from apps.ratings.models import RatingState
from apps.ratings.peaks import PeakRatings, partner_peaks
from apps.ratings.schemas import (
    DEMONSTRATION_RATINGS,
    PartnerRatingResultOut,
    PartnerRatingsOut,
    RatingOut,
    partner_peak_ratings_out,
    rating_out,
)
from apps.ratings.stats import SHARED_KEYS

if TYPE_CHECKING:
    from apps.partners.models import PartnerApplication

# The columns the sharing rule reads, so no name is decrypted.
_SHARING_COLUMNS = (
    "public_code",
    "birth_year",
    "birth_month",
    "account",
    "account__is_active",
)


def partner_players() -> QuerySet[Player]:
    """Players loaded with the columns the partner sharing rule reads."""
    return Player.objects.select_related("account").only(*_SHARING_COLUMNS)


def acting_organizer(application: "PartnerApplication", value: str) -> Organizer | None:
    """The Organizer ``value`` names when it owns or granted
    ``application`` (ADR 0021), else None. Verification is not part of
    the rule, as for the partner match reads (ADR 0085). A malformed code
    runs no query."""
    canonical = normalize(value, CodeType.ORGANIZER)
    if canonical is None:
        return None
    organizer: Organizer | None = (
        organizers_acting_for(application)
        .filter(public_code=canonical)
        .only("pk")
        .first()
    )
    return organizer


def _ratings_by_player(
    player_ids: set[int],
) -> dict[int, dict[RatingFormat, RatingOut]]:
    """The shown players' singles and doubles ratings, by Player row id,
    in one query.

    The query runs even when no player is shown, so the query count never
    tells a partner whether a player was found.
    """
    shown = RatingState.objects.filter(rating_format__in=SHARED_KEYS)
    states = (
        shown.filter(player_id__in=player_ids)
        if player_ids
        # Matches nothing, yet still reaches the database.
        else shown.filter(pk__isnull=True)
    )
    ratings: dict[int, dict[RatingFormat, RatingOut]] = defaultdict(dict)
    for state in states.order_by("player_id", "rating_format"):
        ratings[state.player_id][RatingFormat(state.rating_format)] = rating_out(
            state, own=False
        )
    return ratings


def _item(
    player: Player | None,
    ratings: dict[int, dict[RatingFormat, RatingOut]],
    peaks: dict[int, PeakRatings] | None,
    *,
    sent_code: str | None = None,
    sent_platform_player_id: str | None = None,
) -> PartnerRatingResultOut:
    if player is None:
        return PartnerRatingResultOut(
            player=sent_code,
            platform_player_id=sent_platform_player_id,
            found=False,
            code=None,
            profile_url=None,
            ratings={},
            peak_ratings=None,
        )
    return PartnerRatingResultOut(
        player=sent_code,
        platform_player_id=sent_platform_player_id,
        found=True,
        code=player.public_code,
        profile_url=f"{settings.OPEN_PUBLIC_PROFILE_URL}{player.public_code}",
        ratings=ratings.get(player.pk, {}),
        peak_ratings=(
            None if peaks is None else partner_peak_ratings_out(peaks[player.pk])
        ),
    )


def partner_ratings(
    application: "PartnerApplication",
    *,
    codes: Sequence[str],
    platform_player_ids: Sequence[str],
    organizer_id: int | None,
    include_peaks: bool,
) -> PartnerRatingsOut:
    """One result per value, in request order: every code, then every
    platform player ID.

    ``organizer_id`` is an Organizer the caller checked acts for the
    application; it must be given when ``platform_player_ids`` is not
    empty. Every found player has peak ratings with ``include_peaks``, and
    none has without it.
    """
    canonical = {value: normalize(value, CodeType.PLAYER) for value in codes}
    wanted = {code for code in canonical.values() if code is not None}
    by_code = (
        {
            player.public_code: player
            for player in partner_players().filter(public_code__in=wanted)
        }
        if wanted
        else {}
    )
    by_platform_id: dict[str, Player] = {}
    if platform_player_ids:
        if organizer_id is None:
            raise ValueError("platform player IDs need an organizer")
        by_platform_id = players_for_platform_player_ids(
            application, organizer_id, platform_player_ids
        )

    shown_by_code = {
        code: player
        for code, player in by_code.items()
        if ratings_shared_with_partners(player)
    }
    shown_by_platform_id = {
        value: player
        for value, player in by_platform_id.items()
        if ratings_shared_with_partners(player)
    }
    shown = {player.pk for player in shown_by_code.values()} | {
        player.pk for player in shown_by_platform_id.values()
    }
    ratings = _ratings_by_player(shown)
    peaks = partner_peaks(shown) if include_peaks else None

    results = [
        _item(
            shown_by_code.get(code) if code is not None else None,
            ratings,
            peaks,
            sent_code=value,
        )
        for value, code in ((value, canonical[value]) for value in codes)
    ]
    results += [
        _item(
            shown_by_platform_id.get(value),
            ratings,
            peaks,
            sent_platform_player_id=value,
        )
        for value in platform_player_ids
    ]
    return PartnerRatingsOut(demonstration=DEMONSTRATION_RATINGS, results=results)
