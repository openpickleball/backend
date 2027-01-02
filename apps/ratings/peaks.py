"""Players' peak ratings: the highest reliable rating a match brought them to
(#174, #866).

An organizer may read a peak for division eligibility (hard rule 8), so a
match that was voided or corrected must never keep one inflated. That is why
peaks come from ``MatchUpdate`` (ADR 0162) and never from ``RatingHistory``:
every full replay replaces all update rows, so after it no value rests on a
match that no longer counts, and the ``counted()`` filter leaves out the
match's own row before that replay too. A live update's row (no ``replay``)
is provisional and never counts.

Per rating format there are two peaks: the ``window_peak``, from matches
played in the last ``OPEN_PEAK_RATING_WINDOW_DAYS`` days, and the
``lifetime_high``, from all of them. Each is one row's stored
``rating_after`` with that row's own ``reliability_after``. Only a maximum
over stored values, compared as stored (hard rule 2), and no eligibility
rule.

A match counts only when its stored ``reliability_after`` is
``RELIABLE_FROM`` or more: a rating moves a lot in a player's first matches,
so a high value before that can be a guess (#866). The filter comes before
the highest is picked, so a higher unreliable match never hides a reliable
one, and nothing stands in for a missing peak. ``minimum_reliability`` states
the value the query used. Whether a viewer may see a match's players plays no
part, so the values are the same for every viewer.

``MatchUpdate.players`` holds every player's ratings, so the player's own
two values are taken from it in SQL and the rest never leaves the database.

One SQL statement reads the peaks and the replay behind them, so an answer
never mixes two replays.

Who gets a date: ``player_peaks()`` and ``partner_peaks()`` say who asks.
The value is exact, so its match's date can tie the change to that match,
whose scores and the public engine config then give another player's rating.
The player gets every date. Another Account gets one only in ``singles``, and
only when it may see the opponent's ratings (``others_with_hidden_ratings``).
A category date would name a match's category (ADR 0073), and so could a
``doubles`` date: one match often sets the doubles and the category peak at
the same value. A partner gets none.

Someone who asks every day can still work out the day a window peak's match
was played, when it leaves the window. That is part of any sliding window
and accepted (ADR 0079). The date is not given outright.
"""

from collections import defaultdict
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass
from datetime import date, timedelta
from typing import TYPE_CHECKING, Any

from django.conf import settings
from django.db.models import (
    BooleanField,
    Case,
    DateField,
    Exists,
    ExpressionWrapper,
    F,
    FloatField,
    Func,
    Q,
    QuerySet,
    TextField,
    Value,
    When,
)
from django.db.models.expressions import Expression
from django.db.models.functions import Cast
from django.utils import timezone

from apps.matches.models import Match, MatchParticipant, RatingFormat
from apps.players.models import Player
from apps.ratings.reliability import RELIABLE_FROM
from apps.ratings.stats import (
    ORDER_OF_PLAY,
    SHARED_KEYS,
    others_with_hidden_ratings,
)

if TYPE_CHECKING:
    from django.contrib.auth.models import _User


@dataclass(frozen=True, slots=True)
class Peak:
    """One match's stored rating after it, with the same row's reliability.

    ``reached_on`` is the date the match was played, or None when the
    asker may not have it.
    """

    rating: float
    reliability: float
    reached_on: date | None


@dataclass(frozen=True, slots=True)
class FormatPeaks:
    """A player's two peaks in one rating format. ``window_peak`` is None
    when no match played in the window counts for a peak."""

    window_peak: Peak | None
    lifetime_high: Peak


@dataclass(frozen=True, slots=True)
class PeakReplay:
    """The provenance of the replay behind the peaks (hard rule 4)."""

    as_of: date
    engine_version: str
    config_version: str
    config_fingerprint: str
    params_version: str | None
    spec_version: str


@dataclass(frozen=True, slots=True)
class PeakRatings:
    """A player's peaks. ``replay`` is None when there is no peak.

    ``minimum_reliability`` is the lowest ``reliability_after`` that counts,
    also when there is no peak.
    """

    window_days: int
    window_start: date
    minimum_reliability: float
    replay: PeakReplay | None
    formats: Mapping[RatingFormat, FormatPeaks]


def player_peaks(
    player: Player,
    viewer: "_User",
    *,
    formats: Collection[RatingFormat],
    today: date | None = None,
) -> PeakRatings:
    """``player``'s peaks in ``formats``, as ``viewer`` may see them.

    The caller has already checked that ``viewer`` may see the player's
    ratings in ``formats``. One query.
    """
    reached_on: Expression | F = F("match__played_on")
    if viewer.pk != player.account_id:
        reached_on = Case(
            When(
                Q(match__rating_updates__rating_format=RatingFormat.SINGLES)
                & ~Exists(others_with_hidden_ratings(player, viewer)),
                then=reached_on,
            )
        )
    return _peaks({player.pk}, formats=formats, reached_on=reached_on, today=today)[
        player.pk
    ]


def partner_peaks(
    player_ids: Collection[int], *, today: date | None = None
) -> dict[int, PeakRatings]:
    """The singles and doubles peaks of each player in ``player_ids``, by
    Player row id, with no date.

    The caller has already checked that partners may see the players. One
    query, however many players: also with none, so the query count never
    tells a partner whether a player was found.
    """
    return _peaks(
        player_ids,
        formats=SHARED_KEYS,
        reached_on=Value(None, output_field=DateField()),
        today=today,
    )


def own_value(key: str) -> Cast:
    """The participant's own ``key`` from the update row's ``players``, for
    a query on ``MatchParticipant`` (``apps.ratings.match_changes`` too)."""
    return Cast(
        Func(
            F("match__rating_updates__players"),
            F("player__public_code"),
            Value(key),
            function="jsonb_extract_path_text",
            output_field=TextField(),
        ),
        FloatField(),
    )


def _rows(
    player_ids: Collection[int],
    *,
    formats: Collection[RatingFormat],
    reached_on: Expression | F,
    window_start: date,
) -> QuerySet[MatchParticipant, dict[str, Any]]:
    """At most two rows per player and rating format: the highest rating
    from a match in the window, and the highest from one before it, of the
    matches after which the player's reliability was ``RELIABLE_FROM`` or
    more. A tie goes to the first match in the order of play."""
    asked = (
        MatchParticipant.objects.filter(player__in=player_ids)
        if player_ids
        # Matches nothing, yet still reaches the database.
        else MatchParticipant.objects.filter(pk__isnull=True)
    )
    rows: QuerySet[MatchParticipant, dict[str, Any]] = (
        # One ``filter()`` for both conditions on the update rows: a second
        # one would join them again. The annotations reuse that join.
        asked.filter(
            match__in=Match.objects.counted(),
            match__rating_updates__replay__isnull=False,
            match__rating_updates__rating_format__in=formats,
        )
        .annotate(
            rating_format=F("match__rating_updates__rating_format"),
            in_window=ExpressionWrapper(
                Q(match__played_on__gte=window_start), output_field=BooleanField()
            ),
            rating=own_value("rating_after"),
            reliability=own_value("reliability_after"),
            reached_on=reached_on,
            **{
                f"replay_{field}": F(f"match__rating_updates__replay__{field}")
                for field in PeakReplay.__dataclass_fields__
            },
        )
        # Before the highest is picked. It also drops a row that does not
        # name the player.
        .filter(reliability__gte=RELIABLE_FROM)
        .order_by(
            "player_id",
            "rating_format",
            "in_window",
            F("rating").desc(),
            *ORDER_OF_PLAY,
        )
        .distinct("player_id", "rating_format", "in_window")
        .values(
            "player_id",
            "rating_format",
            "in_window",
            "rating",
            "reliability",
            "reached_on",
            *(f"replay_{field}" for field in PeakReplay.__dataclass_fields__),
        )
    )
    return rows


def _peaks(
    player_ids: Collection[int],
    *,
    formats: Collection[RatingFormat],
    reached_on: Expression | F,
    today: date | None,
) -> dict[int, PeakRatings]:
    window_days = settings.OPEN_PEAK_RATING_WINDOW_DAYS
    # UTC, as every date the backend works out.
    window_start = (today or timezone.now().date()) - timedelta(days=window_days)
    replay: PeakReplay | None = None
    by_player: dict[int, dict[RatingFormat, dict[bool, Peak]]] = defaultdict(
        lambda: defaultdict(dict)
    )
    for row in _rows(
        player_ids,
        formats=formats,
        reached_on=reached_on,
        window_start=window_start,
    ):
        # Every row names the newest replay: it replaced them all.
        replay = PeakReplay(
            **{
                field: row[f"replay_{field}"]
                for field in PeakReplay.__dataclass_fields__
            }
        )
        by_player[row["player_id"]][RatingFormat(row["rating_format"])][
            row["in_window"]
        ] = Peak(
            rating=row["rating"],
            reliability=row["reliability"],
            reached_on=row["reached_on"],
        )
    return {
        player_id: PeakRatings(
            window_days=window_days,
            window_start=window_start,
            minimum_reliability=RELIABLE_FROM,
            replay=replay if player_id in by_player else None,
            formats={
                key: FormatPeaks(
                    window_peak=found.get(True), lifetime_high=_best(found.values())
                )
                for key, found in by_player.get(player_id, {}).items()
            },
        )
        for player_id in player_ids
    }


def _best(peaks: Iterable[Peak]) -> Peak:
    """The higher peak. ``max`` keeps the first of a tie, and the query gives
    the one from before the window first."""
    return max(peaks, key=lambda peak: peak.rating)
