"""Player rankings (issue #259, ADR 0074), leaving them (#322, ADR 0077), and
a Club's ranking of its members (#886, ADR 0175).

A ranking lists the established current ratings in one of the two
official OPEN ratings, singles or doubles (ADR 0103), best first,
optionally narrowed to a region and city, or to one Club's visible
members. Mixed, men's, and women's
doubles are category stats and have no ranking. It reads the
engine's stored values (``RatingState``) and only sorts and filters them:
no rating is computed or rounded here (hard rule 2).

``ranking_candidates()`` is the one eligibility function. Every ranking
query, this one and any later one (the MCP tool, #262, or a partner
ranking, which needs its own ADR first), builds its candidates through it,
so a setting that keeps a player out of a ranking is applied in one place
only. (The group standing also reads the player's own ``ranking_visibility``,
only to say why they have none, ADR 0168.) It never reads an age: a player
aged 13 to 17 is kept out by ``ranking_visibility``, which starts private
for them and which they cannot widen before 18 (ADR 0097), so no ranking
changes on an 18th birthday (ADR 0031). It reads no current ratings setting: every
signed-in Account sees current ratings (ADR 0097). The viewer's own entry
follows the same rules as everyone else's, and no "my position" is
offered (ADR 0074 decision 1).
"""

from dataclasses import dataclass
from datetime import date

from django.db.models import F, QuerySet, Value
from django.db.models.expressions import Window
from django.db.models.functions import Lower, Rank
from django.db.models.lookups import Exact

from apps.matches.models import OFFICIAL_RATING_FORMATS, OfficialRatingFormat
from apps.players.memberships import visible_members
from apps.players.models import Visibility
from apps.ratings.models import RatingReplay, RatingState

# Fixed text: only the two official ratings have rankings (ADR 0103).
CATEGORY_RANKING_MESSAGE = "Only singles and doubles have rankings."


@dataclass(frozen=True)
class Area:
    """A region, and optionally a city in it, stripped and not empty.

    Matched against the player's own region and city ignoring case, after
    the database lowercases both sides, so the comparison is the same
    function on each.
    """

    region: str
    city: str | None = None


def ranking_candidates(
    rating_format: OfficialRatingFormat | str,
    area: Area | None = None,
    *,
    club_id: int | None = None,
) -> QuerySet[RatingState]:
    """The ratings a ranking in ``rating_format`` (and ``area``, or the Club)
    may list.

    ``rating_format`` must be an official rating, singles or doubles
    (ADR 0103): any other format raises ``ValueError`` with fixed text, so
    no caller can list a category ranking. A rating qualifies only when
    every one of these holds:

    - it is in ``rating_format`` and the engine labels it ``established``;
    - its Player has a birth year and month (``isnull``, which works on
      the encrypted columns without decrypting them), so a Player whose
      were removed never appears, even if a removal path forgot a step;
    - its Player's Account is active;
    - its Player's ``ranking_visibility`` is ``SIGNED_IN``;
    - with an area, its Player's ``city_region_visibility`` and
      ``area_ranking_visibility`` are ``SIGNED_IN``, and its region (and
      city, when given) equals the area's, ignoring case;
    - with ``club_id``, its Player is one of that Club's
      ``visible_members()``, the rule of the member list, so nobody is
      ranked in a Club whose list leaves them out. The area settings are not
      read for a Club (ADR 0175). The caller checks that the Club is shown.

    A Player with no privacy row never qualifies (the join finds none).
    The deprecated ``division_ranking_visibility`` is not read (ADR 0103).
    """
    if rating_format not in OFFICIAL_RATING_FORMATS:
        raise ValueError(CATEGORY_RANKING_MESSAGE)
    shown = Visibility.SIGNED_IN
    candidates = RatingState.objects.filter(
        rating_format=rating_format,
        established=True,
        player__birth_year__isnull=False,
        player__birth_month__isnull=False,
        player__account__is_active=True,
        player__privacy__ranking_visibility=shown,
    )
    if area is not None:
        candidates = candidates.filter(
            Exact(Lower("player__region"), Lower(Value(area.region))),
            player__privacy__city_region_visibility=shown,
            player__privacy__area_ranking_visibility=shown,
        )
        if area.city is not None:
            candidates = candidates.filter(
                Exact(Lower("player__city"), Lower(Value(area.city)))
            )
    if club_id is not None:
        candidates = candidates.filter(player__in=visible_members(club_id))
    return candidates


@dataclass(frozen=True)
class RankingEntry:
    """One listed rating, with its rank among the players shown."""

    rank: int
    state: RatingState


@dataclass(frozen=True)
class RankingPage:
    """One page of a ranking.

    ``area_too_small`` is True when an area ranking has fewer candidates
    than ``minimum``: it then lists nobody. ``has_more`` says whether more
    entries exist within the depth. There is no total count.
    """

    entries: list[RankingEntry]
    has_more: bool
    area_too_small: bool
    as_of: date | None


def latest_replay_as_of() -> date | None:
    """The ``as_of`` of the latest replay, by row id, or None before any."""
    value: date | None = (
        RatingReplay.objects.order_by("-pk").values_list("as_of", flat=True).first()
    )
    return value


def ranking_page(
    rating_format: OfficialRatingFormat | str,
    area: Area | None,
    *,
    offset: int,
    limit: int,
    depth: int,
    minimum: int,
    club_id: int | None = None,
) -> RankingPage:
    """The entries ``offset`` to ``offset + limit`` of a ranking.

    Ordered by rating, then reliability (both descending), then OPEN Code,
    so the order is total and pages never overlap on a tie. Ranks are
    ``RANK()`` over the rating alone, among the players this ranking may
    show: exactly equal stored ratings share a rank (1, 2, 2, 4). Stored
    values are compared as they are, never rounded. The caller checks
    that ``offset + limit`` does not pass ``depth``. ``minimum`` is read only
    with an area. A format that is not
    an official rating raises ``ValueError`` (``ranking_candidates``).

    Loads only the columns an entry shows, so no encrypted field is read.
    """
    as_of = latest_replay_as_of()
    candidates = ranking_candidates(rating_format, area, club_id=club_id)
    if area is not None and candidates[:minimum].count() < minimum:
        return RankingPage(entries=[], has_more=False, area_too_small=True, as_of=as_of)
    # One more row than asked, to tell whether more exist within the depth.
    end = offset + limit + (1 if offset + limit < depth else 0)
    rows = list(
        candidates.select_related("player")
        .only(
            "rating",
            "params_version",
            "reliability",
            "established",
            "calculated_as_of",
            "live_updates_since_recalculation",
            "player__public_code",
            "player__display_name",
        )
        .annotate(rank=Window(Rank(), order_by=F("rating").desc()))
        .order_by("-rating", "-reliability", "player__public_code")[offset:end]
    )
    return RankingPage(
        entries=[RankingEntry(rank=row.rank, state=row) for row in rows[:limit]],
        has_more=len(rows) > limit,
        area_too_small=False,
        as_of=as_of,
    )
