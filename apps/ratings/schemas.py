"""Response schemas for Ratings and rating history (issue #53).

A rating is always returned with its reliability: the OPEN standard
requires any app that shows an OPEN rating to show its reliability next
to it. Every rating is a demonstration rating while the engine is a
demonstration package, so every entry, and the lookup's answer,
carries ``demonstration: true``. Values are returned as stored, never
rounded (hard rule 2). No row id or replay id is returned.

A rating history item names the Match behind a live update by its OPEN
Code, only when the viewer may see that Match (issue #359): the caller
passes the code it may show, or None (``apps.ratings.api``: never for a
replay or removed row; for another Account only for a live update from a
singles Match confirmed now, while the player's match history and the
opponent's current ratings and rating history are shown to it).

``PlayerStatsOut`` is a player's stats per rating format (issue #359):
plain counts, sums, and means of stored game scores and stored ratings,
each rating mean with the mean reliability of the same players, labeled
``demonstration: true`` like the ratings they sit next to.

``PlayerPartnerStatsOut`` and ``HeadToHeadOut`` are a player's partner
records and head-to-head record (issue #56): plain counts of counted
matches, with no rating and no rating format. A Private player shows as
``ParticipantOut`` with no code, as in a match (ADR 0015).

``PlayerPeakRatingsOut`` is a player's peak ratings (#174): per rating
format, the window peak and the lifetime high, each a stored replay
row's values with its reliability and its replay's provenance (hard rule
4), never a live update, only on the current rating's parameter set and
since its latest removal, labeled ``demonstration: true``. Another Account
gets no replay on a doubles category (ADR 0073).

``RatingStatusOut`` is the public rating status (#140, ADR 0069): times,
an age, and versions only, never a rating or a code.
"""

from datetime import date, datetime
from typing import Final, Literal

from ninja import Field, Schema

from apps.matches.models import RatingFormat
from apps.matches.schemas import ParticipantOut
from apps.ratings.models import RatingChangeKind, RatingHistory, RatingState
from apps.ratings.peaks import FormatPeaks, PeakRatings
from apps.ratings.records import HeadToHead, PartnerRecord, RecordCounts
from apps.ratings.stats import SHARED_KEYS, FormatStats

# True while the engine is a demonstration package (CLAUDE.md, decision Q4).
DEMONSTRATION_RATINGS: Final = True

_RELIABILITY = (
    "OPEN-earned reliability, 0 to 100. The OPEN standard requires any app "
    "that shows an OPEN rating to show its reliability next to it."
)
_IMPORTED_RELIABILITY = (
    "The reliability carried from an external rating, 0 to 100, shown apart "
    "from the OPEN-earned reliability. Null when there is none."
)
_PROVISIONAL = (
    "True when the rating holds live updates not yet confirmed by a replay of "
    "the ledger, or was never replayed. A provisional rating can change at "
    "the next replay."
)
_ESTABLISHED = "True once the rating rests on enough matches to be established."
_SPEC_VERSION = "The OPEN rating spec version the rating follows."
_DEMONSTRATION = (
    "Always true: every rating is a demonstration rating while the rating "
    "engine is a demonstration package."
)
_PLAY_DETAIL_SHOWN = (
    "The player always sees it. Anyone else sees it only on the singles and "
    "doubles ratings, and gets null on mixed, men's, and women's doubles, "
    "whose counts and dates could be tied to matches and name the other "
    "players' gender divisions."
)
_MATCHES_PLAYED = (
    "How many matches the rating rests on: the confirmed matches the engine "
    "counted in this rating format, as of the rating's last change. "
    + _PLAY_DETAIL_SHOWN
)
_LAST_PLAYED = (
    "The date of the player's latest match the engine counted in this rating "
    "format; null when there is none. " + _PLAY_DETAIL_SHOWN
)


class RatingOut(Schema):
    """A player's current rating in one rating format, with its reliability.

    The OPEN standard requires any app that shows an OPEN rating to show its
    reliability next to it. Every rating is a demonstration rating while
    the engine is a demonstration package.
    """

    rating: float = Field(description="The rating, as the engine gave it.")
    reliability: float = Field(description=_RELIABILITY)
    imported_reliability: float | None = Field(description=_IMPORTED_RELIABILITY)
    provisional: bool = Field(description=_PROVISIONAL)
    established: bool = Field(description=_ESTABLISHED)
    spec_version: str = Field(description=_SPEC_VERSION)
    demonstration: Literal[True] = Field(description=_DEMONSTRATION)
    updated_at: datetime = Field(description="When the rating last changed.")
    matches_played: int | None = Field(description=_MATCHES_PLAYED)
    last_played: date | None = Field(description=_LAST_PLAYED)


class PlayerRatingsOut(Schema):
    """A player's current ratings, one per rating format the player has.

    The OPEN standard requires any app that shows an OPEN rating to show its
    reliability next to it. Every rating is a demonstration rating while
    the engine is a demonstration package.
    """

    code: str = Field(description="The player's OPEN Code.")
    profile_url: str = Field(description="The player's public profile page.")
    demonstration: Literal[True] = Field(description=_DEMONSTRATION)
    ratings: dict[RatingFormat, RatingOut] = Field(
        description=(
            "The player's ratings keyed by rating format. Only the formats "
            "the player has a rating in appear; empty when none."
        )
    )


class RatingHistoryItemOut(Schema):
    """One change to a player's rating in one rating format.

    ``kind`` says what caused it: a live update from one match, a replay of
    the ledger, or its removal by a replay that no longer produces it (the
    values are then the ones removed). A live update names its match and
    the change it made; a replay or removed row names neither. The OPEN
    standard requires any app
    that shows an OPEN rating to show its reliability next to it. Every
    rating is a demonstration rating while the engine is a demonstration
    package.
    """

    rating_format: RatingFormat
    kind: RatingChangeKind
    rating: float = Field(description="The rating after the change.")
    reliability: float = Field(description=_RELIABILITY)
    imported_reliability: float | None = Field(description=_IMPORTED_RELIABILITY)
    provisional: bool = Field(description=_PROVISIONAL)
    established: bool = Field(description=_ESTABLISHED)
    spec_version: str = Field(description=_SPEC_VERSION)
    demonstration: Literal[True] = Field(description=_DEMONSTRATION)
    recorded_at: datetime = Field(description="When the change was recorded.")
    match: str | None = Field(
        description=(
            "The OPEN Code of the match behind a live update. Null for a "
            "replay or removed row. The player always sees it. Anyone else "
            "sees it only for a live update from a singles match that is "
            "confirmed now, while the player's match history is shown to "
            "them and the opponent's current ratings and rating history are "
            "both shown to them too; otherwise it is null. A doubles match's code is never shown to "
            "anyone else."
        )
    )
    delta: float | None = Field(
        description=(
            "The change the live update made to the rating, as the engine gave "
            "it. Null for a replay or removed row."
        )
    )


def rating_out(state: RatingState, *, own: bool) -> RatingOut:
    """``state`` as a rating. ``own`` is True when the viewer is the player.

    Another viewer gets ``matches_played`` and ``last_played`` only on
    ``SHARED_KEYS`` (singles and doubles): on a doubles category they could
    be tied to the player's matches and reveal each match's category, so
    the other players' gender divisions (ADR 0024, ADR 0073).
    """
    shown = own or state.rating_format in SHARED_KEYS
    return RatingOut(
        rating=state.rating,
        reliability=state.reliability,
        imported_reliability=state.imported_reliability,
        provisional=state.provisional,
        established=state.established,
        spec_version=state.spec_version,
        demonstration=DEMONSTRATION_RATINGS,
        updated_at=state.updated_at,
        matches_played=state.matches_played if shown else None,
        last_played=state.last_played if shown else None,
    )


def rating_history_item_out(
    row: RatingHistory, *, match: str | None
) -> RatingHistoryItemOut:
    """``row`` as an item. ``match`` is the match code the viewer may see."""
    return RatingHistoryItemOut(
        rating_format=RatingFormat(row.rating_format),
        kind=RatingChangeKind(row.kind),
        rating=row.rating,
        reliability=row.reliability,
        imported_reliability=row.imported_reliability,
        provisional=row.provisional,
        established=row.established,
        spec_version=row.spec_version,
        demonstration=DEMONSTRATION_RATINGS,
        recorded_at=row.created_at,
        match=match,
        delta=row.delta,
    )


_PEAKS_FROM_REPLAYS = (
    "From replays of the ledger only, never a live update, so a peak is "
    "always an authoritative rating. Only replays on the current rating's "
    "engine parameter set count, and only those since the rating was last "
    "removed."
)
_PEAK_REPLAY = (
    "The replay that set this peak. The player always sees it. Anyone else "
    "gets null on mixed, men's, and women's doubles: a replay's date could "
    "be tied to a match and name the other players' gender divisions."
)


class PeakReplayOut(Schema):
    """The replay that set a peak rating: its date and provenance."""

    as_of: date = Field(
        description="The replay's as-of date: the date of the peak rating."
    )
    config_version: str = Field(description="The engine config version used.")
    config_fingerprint: str = Field(
        description="The fingerprint of the engine config used."
    )
    params_version: str | None = Field(
        description="The engine parameter set version used, as the engine gave it."
    )
    engine_version: str = Field(description="The rating engine version used.")
    spec_version: str = Field(description=_SPEC_VERSION)


class PeakRatingOut(Schema):
    """A peak rating, with its reliability and the replay that set it.

    The values are those the replay stored, never rounded. The OPEN
    standard requires any app that shows an OPEN rating to show its
    reliability next to it. Every rating is a demonstration rating while
    the engine is a demonstration package.
    """

    rating: float = Field(description="The rating, as the engine gave it.")
    reliability: float = Field(description=_RELIABILITY)
    imported_reliability: float | None = Field(description=_IMPORTED_RELIABILITY)
    established: bool = Field(description=_ESTABLISHED)
    spec_version: str = Field(description=_SPEC_VERSION)
    demonstration: Literal[True] = Field(description=_DEMONSTRATION)
    replay: PeakReplayOut | None = Field(description=_PEAK_REPLAY)


class FormatPeaksOut(Schema):
    """A player's two peak ratings in one rating format."""

    window_peak: PeakRatingOut | None = Field(
        description=(
            "The highest rating of a replay whose as-of date is on or after "
            "window_start. For organizers who choose to base division "
            "eligibility on it: OPEN applies no eligibility rule. Null when no "
            "replay falls in the window; never the current rating. "
            + _PEAKS_FROM_REPLAYS
        )
    )
    lifetime_high: PeakRatingOut = Field(
        description=(
            "The highest rating of any replay, labeled apart from the window "
            "peak. Not meant for division eligibility. " + _PEAKS_FROM_REPLAYS
        )
    )


class PlayerPeakRatingsOut(Schema):
    """A player's peak ratings, one entry per rating format the player has.

    A tie goes to the earliest replay, the date the rating was first
    reached. The OPEN standard requires any app that shows an OPEN rating
    to show its reliability next to it. Every rating is a demonstration
    rating while the engine is a demonstration package.
    """

    code: str = Field(description="The player's OPEN Code.")
    demonstration: Literal[True] = Field(description=_DEMONSTRATION)
    window_days: int = Field(description="How many days back the window peak reaches.")
    window_start: date = Field(
        description=(
            "The first day of the window: today's UTC date less window_days. "
            "A replay on this date is in the window."
        )
    )
    peaks: dict[RatingFormat, FormatPeaksOut] = Field(
        description=(
            "The player's peaks keyed by rating format. Only the formats the "
            "player has a current rating in, and a replay for, appear; empty "
            "when none."
        )
    )


def peak_out(row: RatingHistory, *, show_replay: bool) -> PeakRatingOut:
    """``row``, a replay history row with its replay loaded, as a peak."""
    replay = row.replay
    return PeakRatingOut(
        rating=row.rating,
        reliability=row.reliability,
        imported_reliability=row.imported_reliability,
        established=row.established,
        spec_version=row.spec_version,
        demonstration=DEMONSTRATION_RATINGS,
        replay=PeakReplayOut(
            as_of=replay.as_of,
            config_version=replay.config_version,
            config_fingerprint=replay.config_fingerprint,
            params_version=replay.params_version,
            engine_version=replay.engine_version,
            spec_version=replay.spec_version,
        )
        if show_replay and replay is not None
        else None,
    )


def format_peaks_out(found: FormatPeaks, *, show_replay: bool) -> FormatPeaksOut:
    """``found`` as one format's peaks, each with its replay when shown."""
    window = found.window_peak
    return FormatPeaksOut(
        window_peak=None
        if window is None
        else peak_out(window, show_replay=show_replay),
        lifetime_high=peak_out(found.lifetime_high, show_replay=show_replay),
    )


def player_peak_ratings_out(
    code: str, found: PeakRatings, *, own: bool
) -> PlayerPeakRatingsOut:
    """``found`` as the answer. ``own`` is True when the viewer is the player.

    Another viewer gets no replay on a doubles category: a replay's date is
    the first after the match that set the peak, so next to the player's
    match history it could name that match's category and the other
    players' gender divisions (ADR 0024, ADR 0073), as ``rating_out``
    withholds ``matches_played`` and ``last_played``.
    """
    return PlayerPeakRatingsOut(
        code=code,
        demonstration=DEMONSTRATION_RATINGS,
        window_days=found.window_days,
        window_start=found.window_start,
        peaks={
            rating_format: format_peaks_out(
                peaks, show_replay=own or rating_format in SHARED_KEYS
            )
            for rating_format, peaks in found.formats.items()
        },
    )


_AVERAGE_RATING = (
    "The plain mean of the current ratings, in this rating format, of the "
    "{who} in the player's counted matches, one value per match and player. "
    "Only ratings the viewer may see count. Another player gets it only "
    "when the player's match history is shown to them. Null when none "
    "counts, and always null for singles."
)
_AVERAGE_RELIABILITY = (
    "The plain mean of the OPEN-earned reliability, 0 to 100, of the same "
    "{who} whose ratings make the rating mean. Null exactly when that mean is "
    "null. The OPEN standard requires any app that shows an OPEN rating to "
    "show its reliability next to it."
)


class FormatStatsOut(Schema):
    """A player's stats in one rating format, from counted matches only.

    Counts, sums, and plain means of the stored game scores, and plain
    means of other players' stored current ratings, each with the mean
    reliability of the same players: the OPEN standard requires any app
    that shows an OPEN rating to show its reliability next to it. Every
    rating is a demonstration rating while the engine is a demonstration
    package.
    """

    matches_played: int = Field(description="Counted matches played.")
    wins: int = Field(description="Matches the player's team won more games in.")
    losses: int = Field(description="Matches the other team won more games in.")
    games_played: int = Field(description="Games played in those matches.")
    points_won: int = Field(description="Points the player's team scored.")
    points_lost: int = Field(description="Points the other team scored.")
    average_points_won_per_game: float | None = Field(
        description="Points won divided by games played. Null with no game."
    )
    average_points_lost_per_game: float | None = Field(
        description="Points lost divided by games played. Null with no game."
    )
    points_won_percentage: float | None = Field(
        description=(
            "100 times points won divided by all points played. Null with no point."
        )
    )
    average_partner_rating: float | None = Field(
        description=_AVERAGE_RATING.format(who="partners")
    )
    average_opponent_rating: float | None = Field(
        description=_AVERAGE_RATING.format(who="opponents")
    )
    average_partner_reliability: float | None = Field(
        description=_AVERAGE_RELIABILITY.format(who="partners")
    )
    average_opponent_reliability: float | None = Field(
        description=_AVERAGE_RELIABILITY.format(who="opponents")
    )
    demonstration: Literal[True] = Field(description=_DEMONSTRATION)


class PlayerStatsOut(Schema):
    """A player's stats, one entry per rating format with a counted match.

    A doubles match counts under its own rating format and under overall
    doubles. Another player gets only ``singles`` and ``doubles``: mixed,
    men's, and women's doubles name the players' gender divisions. Every
    rating is a demonstration rating while the engine is a
    demonstration package.
    """

    code: str = Field(description="The player's OPEN Code.")
    demonstration: Literal[True] = Field(description=_DEMONSTRATION)
    stats: dict[RatingFormat, FormatStatsOut] = Field(
        description=(
            "The player's stats keyed by rating format. Only the formats with "
            "a counted match appear; empty when none."
        )
    )


def format_stats_out(found: FormatStats) -> FormatStatsOut:
    return FormatStatsOut(
        matches_played=found.matches_played,
        wins=found.wins,
        losses=found.losses,
        games_played=found.games_played,
        points_won=found.points_won,
        points_lost=found.points_lost,
        average_points_won_per_game=found.average_points_won_per_game,
        average_points_lost_per_game=found.average_points_lost_per_game,
        points_won_percentage=found.points_won_percentage,
        average_partner_rating=found.average_partner_rating,
        average_opponent_rating=found.average_opponent_rating,
        average_partner_reliability=found.average_partner_reliability,
        average_opponent_reliability=found.average_opponent_reliability,
        demonstration=DEMONSTRATION_RATINGS,
    )


_RECORD_MATCHES = "Counted matches played."
_RECORD_WINS = "Matches the player's team won more games in."
_RECORD_LOSSES = "Matches the other team won more games in."


class RecordOut(Schema):
    """A record from counted matches only, from the player's side.

    A match with equal games won, or no game, counts as played but is
    neither a win nor a loss.
    """

    matches_played: int = Field(description=_RECORD_MATCHES)
    wins: int = Field(description=_RECORD_WINS)
    losses: int = Field(description=_RECORD_LOSSES)


class PartnerRecordOut(Schema):
    """The player's record with one partner, in counted doubles matches.

    Every doubles match counts, whatever its rating format.
    """

    partner: ParticipantOut = Field(
        description=(
            "The partner. Every partner whose Account is inactive is merged "
            "into one Private player item with a null code, listed last."
        )
    )
    matches_played: int = Field(description=_RECORD_MATCHES)
    wins: int = Field(description=_RECORD_WINS)
    losses: int = Field(description=_RECORD_LOSSES)


class PlayerPartnerStatsOut(Schema):
    """A player's record with each partner in counted doubles matches."""

    code: str = Field(description="The player's OPEN Code.")
    partners: list[PartnerRecordOut] = Field(
        description=(
            "One item per partner, most matches first, then most wins, then "
            "by the partner's OPEN Code; the Private player item last. Empty "
            "when the player has no counted doubles match."
        )
    )


class HeadToHeadOut(Schema):
    """A player's record against one opponent, from the player's side.

    Counts counted matches where the two were on opposite teams. Doubles
    is overall doubles only: mixed, men's, and women's doubles name the
    players' gender divisions.
    """

    code: str = Field(description="The player's OPEN Code.")
    opponent: ParticipantOut = Field(description="The opponent.")
    overall: RecordOut = Field(description="Every counted match between the two.")
    singles: RecordOut = Field(description="Their counted singles matches.")
    doubles: RecordOut = Field(
        description="Their counted doubles matches, in every rating format."
    )


def record_out(found: RecordCounts) -> RecordOut:
    return RecordOut(
        matches_played=found.matches_played, wins=found.wins, losses=found.losses
    )


def partner_record_out(found: PartnerRecord) -> PartnerRecordOut:
    return PartnerRecordOut(
        partner=ParticipantOut(code=found.code, display_name=found.display_name),
        matches_played=found.record.matches_played,
        wins=found.record.wins,
        losses=found.record.losses,
    )


def head_to_head_out(
    code: str, opponent: ParticipantOut, found: HeadToHead
) -> HeadToHeadOut:
    return HeadToHeadOut(
        code=code,
        opponent=opponent,
        overall=record_out(found.overall),
        singles=record_out(found.singles),
        doubles=record_out(found.doubles),
    )


class RatingStatusOut(Schema):
    """Whether ratings are keeping up with confirmed matches.

    Times, an age, and versions only: no rating, no player, match, club, or
    event code. For the public status page.
    """

    status: Literal["ok", "delayed"] = Field(
        description=(
            "delayed when the oldest confirmed match or ledger change not yet "
            "in ratings has waited longer than the threshold; ok otherwise, "
            "including when nothing is waiting."
        )
    )
    last_rating_update_at: datetime | None = Field(
        description=(
            "When ratings were last updated, by a live update or a replay. "
            "Null before the first update."
        )
    )
    oldest_pending_age_seconds: int | None = Field(
        description=(
            "How long, in seconds, the oldest confirmed match or ledger change "
            "not yet in ratings has waited. Null when nothing is waiting."
        )
    )
    spec_version: str = Field(description="The OPEN rating spec version in use.")
    last_replay_as_of: date | None = Field(
        description=(
            "The as-of date of the last full replay of the ledger. Null before "
            "the first replay."
        )
    )
    last_replay_config_version: str | None = Field(
        description=(
            "The engine config version of the last full replay. Null before "
            "the first replay."
        )
    )
