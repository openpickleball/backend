"""A player's stats in each rating format (issue #359).

Stats count only the matches that count toward ratings
(``Match.objects.counted()``), keyed like ratings: a singles match under
``singles``, a doubles match under its own rating format and under overall
``doubles`` (once, when its rating format is ``doubles``). The doubles
categories (mixed, men's, women's) name the players' gender divisions
(ADR 0024), so only the player's own Account gets those keys; another
Account gets ``singles`` and ``doubles`` only.

Every value is a plain count, sum, or mean of stored game scores, or a
plain mean of other players' current ratings as they are sent
(``apps.ratings.shown``, ADR 0170), so a mean is never below 2.0. Nothing
here is rating math (hard rule 2), and no rating is computed or rounded.

A partner's or opponent's rating goes into a mean only when the viewer may
see that player's current ratings (``PlayerPrivacy.shown_to_signed_in``,
in SQL, ADR 0097): the viewer's own Player, or a Player whose Account is
active. So a mean never reveals a rating the viewer could not look up.
``rating_shown_to()`` is that rule; the rating history uses it too, to
hide a match code next to the rating of an opponent whose Account is
inactive. ``others_with_hidden_ratings()`` asks it of a match's other
players, for the rating history and for the rating change on each match of
a player's match list (ADR 0156).

Every Account that may see the player's stats gets those means: every
signed-in Account sees the match history, which names the partners and
opponents anyway (ADR 0097). Each rating mean comes with the plain mean
of the same players' stored reliability, null exactly when the rating
mean is null: the OPEN standard requires a rating's reliability next to
it.

``player_stats()`` takes two queries, however many matches the player
has.
"""

from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import Enum
from typing import TYPE_CHECKING, cast

from django.db.models import Count, F, OuterRef, Q, QuerySet, Subquery, Sum, Value
from django.db.models.expressions import OrderBy

from apps.matches.models import (
    Match,
    MatchFormat,
    MatchParticipant,
    RatingFormat,
    Team,
)
from apps.players.models import Player
from apps.ratings.models import RatingState
from apps.ratings.shown import shown_rating

if TYPE_CHECKING:
    from django.contrib.auth.models import _User


# The stats keys another Account may see. The doubles categories (mixed,
# men's, women's) name the players' gender divisions, so only the
# player's own Account gets them.
SHARED_KEYS: tuple[RatingFormat, ...] = (RatingFormat.SINGLES, RatingFormat.DOUBLES)

# The ledger's order of play for Match Participant rows, as the engine's
# ``ledger_order``: date, untimed before timed then the instant played
# (stored in UTC), sequence, then the OPEN Code (the engine's match id).
ORDER_OF_PLAY: tuple[str | OrderBy, ...] = (
    "match__played_on",
    F("match__played_at").asc(nulls_first=True),
    "match__sequence",
    "match__public_code",
)


@dataclass(frozen=True, slots=True)
class FormatStats:
    """A player's stats in one rating format, from counted matches only."""

    matches_played: int
    wins: int
    losses: int
    games_played: int
    points_won: int
    points_lost: int
    average_partner_rating: float | None
    average_opponent_rating: float | None
    average_partner_reliability: float | None
    average_opponent_reliability: float | None

    @property
    def average_points_won_per_game(self) -> float | None:
        if not self.games_played:
            return None
        return self.points_won / self.games_played

    @property
    def average_points_lost_per_game(self) -> float | None:
        if not self.games_played:
            return None
        return self.points_lost / self.games_played

    @property
    def points_won_percentage(self) -> float | None:
        points = self.points_won + self.points_lost
        if not points:
            return None
        return 100 * self.points_won / points


@dataclass(slots=True)
class _Totals:
    matches_played: int = 0
    wins: int = 0
    losses: int = 0
    games_played: int = 0
    points_won: int = 0
    points_lost: int = 0
    # (shown rating, stored reliability) per pair.
    partners: list[tuple[float, float]] = field(default_factory=list)
    opponents: list[tuple[float, float]] = field(default_factory=list)


class Outcome(Enum):
    """A counted match's result from one team's side."""

    WIN = "win"
    LOSS = "loss"
    NEITHER = "neither"


def games_won() -> dict[str, Count]:
    """Annotations for a Match Participant row: games each team won.

    ``a_games`` and ``b_games`` count the games of the participant's match
    that team A and team B won. Group by the participation (its ``pk``) so
    the games join cannot repeat a match.
    """
    a_won = Q(match__games__team_a_score__gt=F("match__games__team_b_score"))
    b_won = Q(match__games__team_b_score__gt=F("match__games__team_a_score"))
    return {
        "a_games": Count("match__games", filter=a_won),
        "b_games": Count("match__games", filter=b_won),
    }


def outcome(row: Mapping[str, object]) -> Outcome:
    """The match's result from the side of ``row["team"]``.

    The team that won more games won. Equal games won, or no game, is
    neither a win nor a loss. ``row`` holds ``team`` and the ``games_won()``
    annotations.
    """
    a_games = cast(int, row["a_games"])
    b_games = cast(int, row["b_games"])
    won, lost = (a_games, b_games) if row["team"] == Team.A else (b_games, a_games)
    if won > lost:
        return Outcome.WIN
    if lost > won:
        return Outcome.LOSS
    return Outcome.NEITHER


def stats_keys(rating_format: str) -> list[RatingFormat]:
    """The stats keys a match in ``rating_format`` counts under."""
    own = RatingFormat(rating_format)
    if own in (RatingFormat.SINGLES, RatingFormat.DOUBLES):
        return [own]
    return [own, RatingFormat.DOUBLES]


def rating_shown_to(viewer: "_User") -> Q:
    """Match Participants whose current ratings and rating history
    ``viewer`` may see.

    ``PlayerPrivacy.shown_to_signed_in(viewer)`` in SQL, for a signed-in,
    active viewer: the viewer's own Player, or a Player whose Account is
    active (ADR 0097). A Player with no privacy row fails closed, as
    ``shown_to_signed_in`` cannot be asked of a row that is not there.
    """
    return Q(player__account_id=viewer.pk) | Q(
        player__account__is_active=True, player__privacy__isnull=False
    )


def others_with_hidden_ratings(
    player: Player, viewer: "_User"
) -> QuerySet[MatchParticipant]:
    """The outer row's Match's players other than ``player`` whose current
    ratings and rating history ``viewer`` may not see.

    For ``Exists`` on a query whose rows have a ``match``, such as the
    rating history. While there is one, a rating change of ``player`` tied
    to that match, with its scores and the public engine config, would let
    ``viewer`` solve for a rating it may not look up.
    """
    return (
        MatchParticipant.objects.filter(match=OuterRef("match"))
        .exclude(player=player)
        .exclude(rating_shown_to(viewer))
    )


def _mean(values: list[float]) -> float | None:
    if not values:
        return None
    return sum(values) / len(values)


@dataclass(frozen=True, slots=True)
class _Other:
    """Another player of a counted doubles match, as ``_others`` reads them."""

    team: str
    subject_team: str
    rating_format: str
    format_rating: float | None
    format_reliability: float | None
    format_params: str | None
    doubles_rating: float | None
    doubles_reliability: float | None
    doubles_params: str | None

    def rated(self, key: RatingFormat) -> tuple[float, float] | None:
        """Their (shown rating, reliability) under ``key``, or None."""
        if key == RatingFormat.DOUBLES:
            rating, reliability = self.doubles_rating, self.doubles_reliability
            params_version = self.doubles_params
        else:
            rating, reliability = self.format_rating, self.format_reliability
            params_version = self.format_params
        if rating is None or reliability is None:
            return None
        return shown_rating(rating, params_version), reliability


def player_stats(player: Player, viewer: "_User") -> dict[RatingFormat, FormatStats]:
    """``player``'s stats per rating format, as ``viewer`` may see them.

    Only the formats with a counted match appear, in ``RatingFormat``
    order. Partner and opponent means are for doubles formats only. The
    player's own Account gets every format. Another Account gets only
    ``SHARED_KEYS``: a doubles category names gender divisions (ADR 0024).
    The caller has already checked that ``viewer`` may see the player's
    stats. Every signed-in Account sees the match history, which names
    the partners anyway (ADR 0097), so the means need no further check of
    the player: each mean takes only the ratings of other players whose
    current ratings ``viewer`` may see (``rating_shown_to``), since a mean
    over one partner is that partner's exact rating.
    """
    is_own = viewer.pk == player.account_id
    counted = Match.objects.counted()
    totals: dict[RatingFormat, _Totals] = defaultdict(_Totals)
    # One row per participation: the games join cannot repeat a match.
    own = (
        MatchParticipant.objects.filter(player=player, match__in=counted)
        .values("pk", "team", "match__rating_format")
        .annotate(
            a_points=Sum("match__games__team_a_score"),
            b_points=Sum("match__games__team_b_score"),
            games=Count("match__games"),
            **games_won(),
        )
        .order_by()
    )
    for row in own:
        on_a = row["team"] == Team.A
        a_points = row["a_points"] or 0
        b_points = row["b_points"] or 0
        result = outcome(row)
        for key in stats_keys(row["match__rating_format"]):
            found = totals[key]
            found.matches_played += 1
            found.wins += result == Outcome.WIN
            found.losses += result == Outcome.LOSS
            found.games_played += row["games"]
            found.points_won += a_points if on_a else b_points
            found.points_lost += b_points if on_a else a_points

    for other in _others(player, viewer):
        for key in stats_keys(other.rating_format):
            rated = other.rated(key)
            if rated is None:
                continue
            found = totals[key]
            pairs = (
                found.partners if other.team == other.subject_team else found.opponents
            )
            pairs.append(rated)

    shown = RatingFormat if is_own else SHARED_KEYS
    return {
        key: _format_stats(totals[key])
        for key in shown
        if key in totals and totals[key].matches_played
    }


def _format_stats(found: _Totals) -> FormatStats:
    return FormatStats(
        matches_played=found.matches_played,
        wins=found.wins,
        losses=found.losses,
        games_played=found.games_played,
        points_won=found.points_won,
        points_lost=found.points_lost,
        average_partner_rating=_mean([rating for rating, _ in found.partners]),
        average_opponent_rating=_mean([rating for rating, _ in found.opponents]),
        average_partner_reliability=_mean([value for _, value in found.partners]),
        average_opponent_reliability=_mean([value for _, value in found.opponents]),
    )


def _others(player: Player, viewer: "_User") -> list[_Other]:
    """The other players of ``player``'s counted doubles matches, one row per
    pair, whose current ratings ``viewer`` may see.

    Each row: their team, ``player``'s team, the match's rating format,
    their stored rating, its reliability, and its parameter set in that
    format, and in overall doubles.
    """
    subject_team = MatchParticipant.objects.filter(
        match=OuterRef("match"), player=player
    ).values("team")[:1]
    in_format = RatingState.objects.filter(
        player=OuterRef("player"), rating_format=OuterRef("match__rating_format")
    )
    in_doubles = RatingState.objects.filter(
        player=OuterRef("player"), rating_format=Value(RatingFormat.DOUBLES.value)
    )
    rows = (
        MatchParticipant.objects.filter(
            match__in=Match.objects.counted().filter(participants__player=player),
            match__format=MatchFormat.DOUBLES,
        )
        .exclude(player=player)
        .filter(rating_shown_to(viewer))
        .annotate(
            subject_team=Subquery(subject_team),
            format_rating=Subquery(in_format.values("rating")[:1]),
            format_reliability=Subquery(in_format.values("reliability")[:1]),
            format_params=Subquery(in_format.values("params_version")[:1]),
            doubles_rating=Subquery(in_doubles.values("rating")[:1]),
            doubles_reliability=Subquery(in_doubles.values("reliability")[:1]),
            doubles_params=Subquery(in_doubles.values("params_version")[:1]),
        )
        .values_list(
            "team",
            "subject_team",
            "match__rating_format",
            "format_rating",
            "format_reliability",
            "format_params",
            "doubles_rating",
            "doubles_reliability",
            "doubles_params",
        )
        .order_by()
    )
    return [_Other(*row) for row in rows]
