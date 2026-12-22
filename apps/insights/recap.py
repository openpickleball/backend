"""A player's season recap: one calendar year of their own matches (#737).

The counts cover the matches that count toward ratings
(``Match.objects.counted()``) played in the year, by ``played_on`` as
recorded, singles and doubles together. Every one is a plain count of
stored results and game scores. The most frequent partner is a number of
matches only: nothing here says who it is.

The ratings are stored rating history rows (``apps.ratings.year_ratings``),
returned as they are: nothing is calculated (hard rule 2). They are read
only for a year with enough matches.
"""

from dataclasses import dataclass
from datetime import date
from typing import TYPE_CHECKING

from django.db.models import Count, F, Q

from apps.insights.personal import (
    Shown,
    ShownState,
    others_in_matches,
    own_matches,
    streak_lengths,
)
from apps.matches.models import MatchFormat
from apps.ratings.year_ratings import YearRating, year_ratings

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

# Under this many matches a recap shows plain counts only.
RECAP_MINIMUM = 5


@dataclass(frozen=True, slots=True)
class RecapCloseGames:
    won: int
    lost: int


@dataclass(frozen=True, slots=True)
class RecapPartner:
    """The most frequent partner, as numbers only."""

    matches_together: int
    doubles_matches: int


@dataclass(frozen=True, slots=True)
class SeasonRecap:
    """One calendar year of a player's counted matches."""

    year: int
    state: ShownState
    minimum: int
    needed: int
    matches_played: int
    days_played: int
    best_win_streak: int
    close_games: RecapCloseGames
    partner: RecapPartner | None
    ratings: list[YearRating]


def _most_together(account: "_User", first: date, last: date) -> int | None:
    """The most counted doubles matches played with one partner. One query.

    None when the player had no partner.
    """
    in_year = Q(format=MatchFormat.DOUBLES, played_on__range=(first, last))
    return (
        others_in_matches(account, in_year)
        .filter(team=F("subject_team"))
        .values("player")
        .annotate(together=Count("pk"))
        .order_by("-together")
        .values_list("together", flat=True)
        .first()
    )


def season_recap(account: "_User", year: int) -> SeasonRecap:
    """``account``'s Player's recap of ``year``, over its counted matches.

    The queries do not grow with the matches: one when there is none. An
    Account with no Player gets the empty recap.
    """
    first, last = date(year, 1, 1), date(year, 12, 31)
    matches = own_matches(account, Q(match__played_on__range=(first, last)))
    shown = Shown.of(len(matches), RECAP_MINIMUM)
    doubles = sum(m.format == MatchFormat.DOUBLES for m in matches)
    together = _most_together(account, first, last) if doubles else None
    _, _, best_win = streak_lengths([m.result for m in matches])
    return SeasonRecap(
        year=year,
        state=shown.state,
        minimum=shown.minimum,
        needed=shown.needed,
        matches_played=len(matches),
        days_played=len({m.played_on for m in matches}),
        best_win_streak=best_win,
        close_games=RecapCloseGames(
            won=sum(m.close_won for m in matches),
            lost=sum(m.close_lost for m in matches),
        ),
        partner=(
            None
            if together is None
            else RecapPartner(matches_together=together, doubles_matches=doubles)
        ),
        ratings=year_ratings(account, year) if shown.ready else [],
    )
