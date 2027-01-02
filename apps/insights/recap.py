"""A player's recaps of their own matches: a season (#737), a month, and an
Event (#782).

A season is one calendar year. Every recap covers matches that count toward
ratings (``Match.objects.counted()``), singles and doubles together. A
season or a month takes them by ``played_on`` as recorded. An Event takes
the ones that name it, whatever their dates. ``_counts()`` counts them for
every recap. Every value is a plain count of stored results and game
scores. The most frequent partner is a number of matches only: nothing here
says who it is.

The ratings of a season or a month are stored rating history rows
(``apps.ratings.year_ratings``), sent as shown ratings (ADR 0170): nothing
is calculated here (hard rule 2). They are read only for a period with enough
matches. An Event's recap reads no rating.
"""

from calendar import monthrange
from dataclasses import dataclass
from datetime import date
from typing import TYPE_CHECKING, Any, TypedDict

from django.db.models import Count, F, Q

from apps.events.models import Event
from apps.insights.personal import (
    Shown,
    ShownState,
    others_in_matches,
    own_matches,
    streak_lengths,
)
from apps.matches.models import MatchFormat
from apps.ratings.year_ratings import YearRating, month_ratings, year_ratings

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

# Under this many matches a recap shows plain counts only.
RECAP_MINIMUM = 5
MONTH_RECAP_MINIMUM = 3
EVENT_RECAP_MINIMUM = 2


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
class RecapEvent:
    """The Event a recap is about."""

    code: str
    name: str


class _Counts(TypedDict):
    """What every recap counts over its matches."""

    state: ShownState
    minimum: int
    needed: int
    matches_played: int
    days_played: int
    best_win_streak: int
    close_games: RecapCloseGames
    partner: RecapPartner | None


@dataclass(frozen=True, slots=True, kw_only=True)
class _Recap:
    """The fields of ``_Counts``, which every recap has."""

    state: ShownState
    minimum: int
    needed: int
    matches_played: int
    days_played: int
    best_win_streak: int
    close_games: RecapCloseGames
    partner: RecapPartner | None


@dataclass(frozen=True, slots=True, kw_only=True)
class SeasonRecap(_Recap):
    """One calendar year of a player's counted matches."""

    year: int
    ratings: list[YearRating]


@dataclass(frozen=True, slots=True, kw_only=True)
class MonthRecap(_Recap):
    """One calendar month of a player's counted matches."""

    year: int
    month: int
    ratings: list[YearRating]


@dataclass(frozen=True, slots=True, kw_only=True)
class EventRecap(_Recap):
    """A player's counted matches of one Event."""

    event: RecapEvent


def _most_together(account: "_User", which: Q) -> int | None:
    """The most counted doubles matches, of those ``which`` selects, played
    with one partner. One query.

    None when the player had no partner.
    """
    return (
        others_in_matches(account, which & Q(format=MatchFormat.DOUBLES))
        .filter(team=F("subject_team"))
        .values("player")
        .annotate(together=Count("pk"))
        .order_by("-together")
        .values_list("together", flat=True)
        .first()
    )


def _counts(account: "_User", minimum: int, **which: Any) -> _Counts:
    """The counts over ``account``'s Player's counted matches that ``which``
    selects, as lookups on Match.

    At most two queries, however many matches: one when there is none. An
    Account with no Player has none.
    """
    matches = own_matches(
        account, Q(**{f"match__{lookup}": value for lookup, value in which.items()})
    )
    shown = Shown.of(len(matches), minimum)
    doubles = sum(m.format == MatchFormat.DOUBLES for m in matches)
    together = _most_together(account, Q(**which)) if doubles else None
    _, _, best_win = streak_lengths([m.result for m in matches])
    return _Counts(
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
    )


def season_recap(account: "_User", year: int) -> SeasonRecap:
    """``account``'s Player's recap of ``year``, over its counted matches.

    The queries do not grow with the matches: one when there is none. An
    Account with no Player gets the empty recap.
    """
    counts = _counts(
        account, RECAP_MINIMUM, played_on__range=(date(year, 1, 1), date(year, 12, 31))
    )
    ready = counts["state"] == ShownState.READY
    return SeasonRecap(
        year=year, ratings=year_ratings(account, year) if ready else [], **counts
    )


def month_recap(account: "_User", year: int, month: int) -> MonthRecap:
    """``account``'s Player's recap of one month, over its counted matches.

    As ``season_recap``: at most six queries, and one when there is no match.
    """
    _, days = monthrange(year, month)
    counts = _counts(
        account,
        MONTH_RECAP_MINIMUM,
        played_on__range=(date(year, month, 1), date(year, month, days)),
    )
    ready = counts["state"] == ShownState.READY
    return MonthRecap(
        year=year,
        month=month,
        ratings=month_ratings(account, year, month) if ready else [],
        **counts,
    )


def event_recap(account: "_User", code: str) -> EventRecap | None:
    """``account``'s Player's recap of the Event with the canonical ``code``,
    over its counted matches that name it.

    None when there is no such match, whether the Event exists or not: the
    Event itself is read only once a match is found, so both take the same
    one query. At most three queries, however many matches.
    """
    counts = _counts(account, EVENT_RECAP_MINIMUM, event__public_code=code)
    if not counts["matches_played"]:
        return None
    event = Event.objects.only("public_code", "name").get(public_code=code)
    return EventRecap(
        event=RecapEvent(code=event.public_code, name=event.name), **counts
    )
