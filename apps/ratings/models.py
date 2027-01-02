"""Ratings: each player's current rating per format, its history, and replays.

``RatingState`` is a Player's current Rating in one rating format, one row
per Player and format. ``RatingHistory`` is one row per change to it, with
what caused the change: a live update from one Match, or a replay of the
Ledger (``RatingReplay``), or its removal by a replay that no longer
produces it. ``RatingReplay`` holds one replay's provenance (hard rule 4).
``RatingReplayRequest`` asks for a replay (#47): a change to what counts,
or a match a live update could not take, stores one, and the replay
deletes the requests it took. ADR 0025 records these decisions.
``RatingPercentile`` is a stat, not a rating (#57, ADR 0109): a Player's
percentile in singles or doubles, written only by
``apps.ratings.percentiles`` (the refresh, and Account deletion's step).
``RatingNotice`` (#58, ADR 0145) marks the rating changes a Player's daily
email has not told them about yet, written only by ``apps.ratings.notices``.
``MatchUpdate`` (#55, ADR 0162) is what the engine reported for one Match in
one rating format, for the current Ledger only: every full replay replaces
all of them.

The values are what the engine returned (``engine_adapter.RatingSummary``,
hard rule 2): the backend stores them and never computes or rounds a
rating. ``reliability`` is earned in OPEN matches only: OPEN takes no
external rating (hard rule 5, ADR 0150). Every stored
rating is a demonstration rating while the engine is a demonstration
package.

Write these rows only through ``apps.ratings.services``
(``apply_rating()``, ``record_replay()``, and the replay's removal path).
The ORM guards them:
``RatingHistory`` and ``RatingReplay`` rows are inserted once and never
saved again or deleted (``RatingHistoryImmutable``), and a ``RatingState``
is never bulk inserted or bulk changed, and deleted only by the replay's
private removal path (``services._remove_rating()``): its ``delete()``
and every queryset delete refuse (``RatingStateWriteRefused``).
``QuerySet.update``, ``delete``,
``bulk_update``, and an upsert raise on all three, through the default and
the base manager. ``bulk_create`` still inserts history and replay rows,
skipping the service's checks and Audit Event. Raw SQL and raw saves
(``loaddata``) are not guarded.
"""

import math
from collections.abc import Callable, Collection, Iterable, Mapping
from datetime import date
from typing import Any, ClassVar, NoReturn

from django.contrib.postgres.fields import ArrayField
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import Q
from django.utils import timezone

from apps.clubs.models import _LinkMessagesModel
from apps.events.models import CHOICE_MESSAGES
from apps.matches.models import MatchType, OfficialRatingFormat, RatingFormat
from apps.ratings.engine_adapter import PlayerMatchValues

# Messages never include the submitted value (CLAUDE.md, API). Django's
# defaults for these keys do.
_FLOAT_MESSAGES = {"invalid": "Enter a number."}
_NUMBER_MESSAGES = {"invalid": "Enter a whole number."}
_BOOLEAN_MESSAGES = {
    "invalid": "Enter true or false.",
    "invalid_nullable": "Enter true, false, or nothing.",
}
_DATE_MESSAGE = "Enter a valid date in YYYY-MM-DD format."
_DATE_MESSAGES = {"invalid": _DATE_MESSAGE, "invalid_date": _DATE_MESSAGE}
_PLAYER_MESSAGES = {"invalid": "Choose an existing player."}
_MATCH_MESSAGES = {"invalid": "Choose an existing match."}
_REPLAY_MESSAGES = {"invalid": "Choose an existing replay."}

_RELIABILITY_RANGE = "Reliability must be from 0 to 100."
_RD_NOT_NEGATIVE = "RD cannot be negative."
_NOT_FINITE = "Enter a finite number."
_PARAMS_VERSION_BLANK = (
    "The parameter set version is either empty or names a parameter set."
)
_ONE_STATE = "This player already has a rating in this format."
_KIND_LINKS = (
    "A live update names its match and no replay; a replay row names its "
    "replay; a removed row names its replay and no match."
)
_DELTA_LIVE_ONLY = "Only a live update has a delta."
_COUNTED_WITHIN_CONSIDERED = "A replay cannot count more matches than it considered."
_NET_RATING_CREATED = "Give a finite number for each rating format."
_RELIABILITY_PATH = "Give the engine's reliability path."
_ONE_LIVE_UPDATE = "This match already updated this player's rating in this format."

# Postgres orders NaN above every number, so a finite check needs both
# bounds: NaN fails "< Infinity".
_INFINITY = float("inf")

VERSION_MAX_LENGTH = 64
FINGERPRINT_MAX_LENGTH = 128


def _finite(value: float) -> None:
    if isinstance(value, float) and not math.isfinite(value):
        raise ValidationError(_NOT_FINITE, code="not_finite")


def _finite_condition(field: str) -> Q:
    return Q(**{f"{field}__lt": _INFINITY, f"{field}__gt": -_INFINITY})


def _valid_net_rating_created(value: object) -> None:
    """A mapping of rating format values to finite numbers, never a bool."""
    if not isinstance(value, dict) or not all(
        key in RatingFormat.values
        and type(number) in (int, float)
        and math.isfinite(number)
        for key, number in value.items()
    ):
        raise ValidationError(_NET_RATING_CREATED, code="invalid")


def _is_count(value: object) -> bool:
    return type(value) is int and value >= 0


def _is_optional_count(value: object) -> bool:
    return value is None or _is_count(value)


def _is_finite_number(value: object) -> bool:
    if type(value) not in (int, float):
        return False
    try:
        return math.isfinite(value)  # type: ignore[arg-type]
    except OverflowError:  # an int too large for a float
        return False


def _is_iso_date(value: object) -> bool:
    if type(value) is not str:
        return False
    try:
        return date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False


def _fits(value: object, checks: Mapping[str, Callable[[object], bool]]) -> bool:
    """True for a dict with exactly the keys of ``checks``, each value passing."""
    return (
        isinstance(value, dict)
        and value.keys() == checks.keys()
        and all(check(value[key]) for key, check in checks.items())
    )


# The stored form of ``engine_adapter.AssumedMatch`` and ``ReliabilityPath``.
_ASSUMED_MATCH_CHECKS: Mapping[str, Callable[[object], bool]] = {
    "match_type": lambda value: type(value) is str and value in MatchType.values,
    "best_of": _is_count,
    "games_played": _is_count,
    "game_target": _is_count,
    "effective_weight": _is_finite_number,
    "played_on": _is_iso_date,
}
_RELIABILITY_PATH_CHECKS: Mapping[str, Callable[[object], bool]] = {
    "target": _is_finite_number,
    "verified_matches_needed": _is_count,
    "matches_needed_new_contacts": _is_optional_count,
    "matches_needed_same_contacts": _is_optional_count,
    "connectivity_capped": lambda value: type(value) is bool,
    "assumed_match": lambda value: _fits(value, _ASSUMED_MATCH_CHECKS),
}


def _valid_reliability_path(value: object) -> None:
    """The stored reliability path: exactly its keys, with plain values."""
    if not _fits(value, _RELIABILITY_PATH_CHECKS):
        # Not "invalid": JSONField replaces the message of that code with its own.
        raise ValidationError(_RELIABILITY_PATH, code="invalid_path")


_RELIABILITY_VALIDATORS: list[Callable[[Any], None]] = [
    _finite,
    MinValueValidator(0, message=_RELIABILITY_RANGE),
    MaxValueValidator(100, message=_RELIABILITY_RANGE),
]


class RatingChangeKind(models.TextChoices):
    """What caused a change to a player's rating."""

    LIVE_UPDATE = "live_update", "Live update"
    REPLAY = "replay", "Replay"
    REMOVED = "removed", "Removed by a replay"


class RatingHistoryImmutable(RuntimeError):
    """Raised when code tries to change or delete a history or replay row.

    The message is fixed text.
    """

    message: ClassVar[str] = (
        "Rating history and replays are append-only: they cannot be changed or deleted."
    )

    def __init__(self) -> None:
        super().__init__(self.message)


class RatingStateWriteRefused(RuntimeError):
    """Raised when code tries to delete, bulk insert, or bulk change a rating state.

    The message is fixed text.
    """

    message: ClassVar[str] = (
        "A rating state changes only through apply_rating(): it cannot be "
        "bulk inserted, bulk changed, or deleted."
    )

    def __init__(self) -> None:
        super().__init__(self.message)


# The model and the row are type parameters in each subclass too: django-stubs
# keeps the fields that ``annotate()`` adds in them, and loses them without.
class _GuardedQuerySet[ModelT: models.Model, RowT = ModelT](
    models.QuerySet[ModelT, RowT]
):
    """Refuses bulk changes and deletes before any SQL runs.

    ``bulk_create`` still inserts, but an upsert (``update_conflicts``) is
    refused, since it would update an existing row.
    """

    refused: ClassVar[type[RuntimeError]]

    def _refuse(self) -> NoReturn:
        raise self.refused()

    def update(self, **kwargs: Any) -> NoReturn:
        self._refuse()

    def delete(self) -> NoReturn:
        self._refuse()

    def bulk_update(self, *args: Any, **kwargs: Any) -> NoReturn:
        self._refuse()

    def bulk_create(
        self,
        objs: Iterable[ModelT],
        batch_size: int | None = None,
        ignore_conflicts: bool = False,
        update_conflicts: bool = False,
        update_fields: Collection[str] | None = None,
        unique_fields: Collection[str] | None = None,
    ) -> list[ModelT]:
        if update_conflicts:
            self._refuse()
        return super().bulk_create(
            objs,
            batch_size=batch_size,
            ignore_conflicts=ignore_conflicts,
            update_fields=update_fields,
            unique_fields=unique_fields,
        )


class RatingStateQuerySet[ModelT: "RatingState" = "RatingState", RowT = ModelT](
    _GuardedQuerySet[ModelT, RowT]
):
    """Rating states, never bulk inserted, bulk changed, or deleted.

    A bulk insert would skip ``apply_rating()``'s history row and Audit
    Event.
    """

    refused = RatingStateWriteRefused

    def bulk_create(self, *args: Any, **kwargs: Any) -> NoReturn:
        self._refuse()


class RatingHistoryQuerySet[ModelT: "RatingHistory" = "RatingHistory", RowT = ModelT](
    _GuardedQuerySet[ModelT, RowT]
):
    """Rating history rows, append-only."""

    refused = RatingHistoryImmutable


class RatingReplayQuerySet[ModelT: "RatingReplay" = "RatingReplay", RowT = ModelT](
    _GuardedQuerySet[ModelT, RowT]
):
    """Replays, append-only."""

    refused = RatingHistoryImmutable


class _InsertOnlyModel(models.Model):
    """A row that is inserted once and never saved again or deleted.

    Only a new instance with no primary key may be saved, as a plain
    insert. Raw writes (``loaddata``, raw SQL) skip this. ``refused`` is
    the error the refusals raise.
    """

    refused: ClassVar[type[RuntimeError]] = RatingHistoryImmutable

    class Meta:
        abstract = True

    def save_base(
        self,
        raw: bool = False,
        force_insert: bool | tuple[models.base.ModelBase, ...] = False,
        force_update: bool = False,
        using: str | None = None,
        update_fields: Iterable[str] | None = None,
    ) -> None:
        if (
            force_update
            or update_fields is not None
            or not self._state.adding
            or self.pk is not None
        ):
            raise self.refused()
        super().save_base(
            raw=raw,
            force_insert=force_insert,
            force_update=force_update,
            using=using,
            update_fields=update_fields,
        )

    def delete(self, *args: Any, **kwargs: Any) -> NoReturn:
        raise self.refused()


def _not_blank(field: str, prefix: str) -> models.CheckConstraint:
    return models.CheckConstraint(
        condition=~Q(**{field: ""}), name=f"{prefix}_{field}_not_blank"
    )


def _params_version_not_blank(prefix: str) -> models.CheckConstraint:
    return models.CheckConstraint(
        condition=Q(params_version__isnull=True) | ~Q(params_version=""),
        name=f"{prefix}_params_version_not_blank",
        violation_error_message=_PARAMS_VERSION_BLANK,
    )


def _value_constraints(prefix: str) -> list[models.BaseConstraint]:
    """The checks ``RatingState`` and ``RatingHistory`` share."""
    return [
        models.CheckConstraint(
            condition=Q(rating_format__in=RatingFormat.values),
            name=f"{prefix}_rating_format_valid",
        ),
        models.CheckConstraint(
            condition=Q(reliability__gte=0, reliability__lte=100),
            name=f"{prefix}_reliability_range",
            violation_error_message=_RELIABILITY_RANGE,
        ),
        models.CheckConstraint(
            condition=Q(rd__gte=0),
            name=f"{prefix}_rd_not_negative",
            violation_error_message=_RD_NOT_NEGATIVE,
        ),
        models.CheckConstraint(
            condition=_finite_condition("rating"),
            name=f"{prefix}_rating_finite",
            violation_error_message=_NOT_FINITE,
        ),
        models.CheckConstraint(
            condition=_finite_condition("rd"),
            name=f"{prefix}_rd_finite",
            violation_error_message=_NOT_FINITE,
        ),
        *(
            _not_blank(field, prefix)
            for field in (
                "config_version",
                "parameter_fingerprint",
                "engine_version",
                "spec_version",
            )
        ),
        _params_version_not_blank(prefix),
    ]


class _RatingValues(_LinkMessagesModel):
    """The values of a player's rating in one format, as the engine gave them.

    The fields are ``engine_adapter.RatingSummary``'s, except the reliability
    path, which only ``RatingState`` has (ADR 0163), plus the engine and
    spec versions that produced them (hard rule 4). Each subclass adds its
    own ``player`` link.
    """

    rating_format = models.CharField(
        max_length=16, choices=RatingFormat, error_messages=CHOICE_MESSAGES
    )
    rating = models.FloatField(validators=[_finite], error_messages=_FLOAT_MESSAGES)
    rd = models.FloatField(
        validators=[_finite, MinValueValidator(0, message=_RD_NOT_NEGATIVE)],
        error_messages=_FLOAT_MESSAGES,
        help_text="Rating deviation, the engine's uncertainty",
    )
    reliability = models.FloatField(
        validators=_RELIABILITY_VALIDATORS,
        error_messages=_FLOAT_MESSAGES,
        help_text="OPEN-earned reliability, 0 to 100",
    )
    established = models.BooleanField(error_messages=_BOOLEAN_MESSAGES)
    matches_played = models.PositiveIntegerField(error_messages=_NUMBER_MESSAGES)
    last_played = models.DateField(null=True, blank=True, error_messages=_DATE_MESSAGES)
    calculated_as_of = models.DateField(
        null=True,
        blank=True,
        error_messages=_DATE_MESSAGES,
        help_text="The date of the last replay; empty when never replayed",
    )
    live_updates_since_recalculation = models.PositiveIntegerField(
        error_messages=_NUMBER_MESSAGES
    )
    config_version = models.CharField(max_length=VERSION_MAX_LENGTH)
    # None, not "", when the config is not a published set, as the engine
    # reports it. A check constraint refuses "".
    params_version = models.CharField(  # noqa: DJ001
        max_length=VERSION_MAX_LENGTH,
        null=True,
        blank=True,
        help_text="The published parameter set label; empty when it is not one",
    )
    parameter_fingerprint = models.CharField(max_length=FINGERPRINT_MAX_LENGTH)
    engine_version = models.CharField(max_length=VERSION_MAX_LENGTH)
    spec_version = models.CharField(max_length=VERSION_MAX_LENGTH)

    class Meta:
        abstract = True

    @property
    def provisional(self) -> bool:
        """True when the rating holds live updates not yet replayed (hard rule 3).

        A rating never replayed is provisional too.
        """
        return (
            self.calculated_as_of is None or self.live_updates_since_recalculation > 0
        )


class ReplayReason(models.TextChoices):
    """Why a replay was requested.

    The ``MatchChange`` values (``apps.matches.signals``), plus ``late``
    (a match played before a player's last match), ``replay_needed``
    (a live update that the stored snapshot cannot continue, that could not
    be queued, or that failed in a worker), and
    ``scheduled`` (the scheduled replay that moves inactive players'
    reliability forward, #52, ADR 0060).
    """

    VOID = "void", "Void"
    EDIT = "edit", "Edit"
    DISPUTE = "dispute", "Dispute"
    HOLD = "hold", "Hold"
    RELEASE = "release", "Release"
    LATE = "late", "Late match"
    REPLAY_NEEDED = "replay_needed", "Replay needed"
    SCHEDULED = "scheduled", "Scheduled replay"


# Why a replay ran without a request: an operator ran ``recompute_ratings()``.
RECOMPUTE = "recompute"
# What ``RatingReplay.reasons`` may hold (#812).
REPLAY_REASONS: tuple[str, ...] = (*ReplayReason.values, RECOMPUTE)


class RatingReplay(_InsertOnlyModel):
    """One replay of the Ledger and its provenance (hard rule 4).

    The fields are ``engine_adapter.ReplayProvenance``'s, plus the rating
    spec version (``settings.OPEN_RATING_SPEC_VERSION``), plus ``duration``:
    a measurement, not provenance, of how long the replay took (#141),
    empty for replays stored before it. ``reasons`` is not provenance either:
    why it ran (#812), the distinct reasons of the requests it took and
    ``recompute``, in order of the alphabet, or None for a replay stored
    before the field. Holds no personal data. Append-only.
    """

    created_at = models.DateTimeField(default=timezone.now, editable=False)
    as_of = models.DateField(error_messages=_DATE_MESSAGES)
    config_version = models.CharField(max_length=VERSION_MAX_LENGTH)
    config_fingerprint = models.CharField(max_length=FINGERPRINT_MAX_LENGTH)
    params_version = models.CharField(  # noqa: DJ001 (None as the engine reports it)
        max_length=VERSION_MAX_LENGTH, null=True, blank=True
    )
    parameter_fingerprint = models.CharField(max_length=FINGERPRINT_MAX_LENGTH)
    matches_considered = models.PositiveIntegerField(error_messages=_NUMBER_MESSAGES)
    matches_counted = models.PositiveIntegerField(error_messages=_NUMBER_MESSAGES)
    net_rating_created = models.JSONField(
        blank=True,
        validators=[_valid_net_rating_created],
        help_text="The rating each format's counted updates added, by format",
    )
    engine_version = models.CharField(max_length=VERSION_MAX_LENGTH)
    spec_version = models.CharField(max_length=VERSION_MAX_LENGTH)
    duration = models.DurationField(
        null=True,
        blank=True,
        editable=False,
        help_text=(
            "Wall time from reading the counted ledger to the engine's result, "
            "before the rating writes; empty for replays stored before this field"
        ),
    )
    reasons = ArrayField(
        models.CharField(
            max_length=16,
            choices=[*ReplayReason.choices, (RECOMPUTE, "Run by hand")],
            error_messages=CHOICE_MESSAGES,
        ),
        null=True,
        blank=True,
        editable=False,
        help_text="Why the replay ran; empty for replays stored before this field",
    )

    objects = RatingReplayQuerySet.as_manager()

    class Meta:
        ordering = ("created_at", "id")
        # Django's internal queries use the base manager, so it must be the
        # guarded one too.
        base_manager_name = "objects"
        constraints: ClassVar[list[models.BaseConstraint]] = [
            *(
                _not_blank(field, "ratings_ratingreplay")
                for field in (
                    "config_version",
                    "config_fingerprint",
                    "parameter_fingerprint",
                    "engine_version",
                    "spec_version",
                )
            ),
            _params_version_not_blank("ratings_ratingreplay"),
            models.CheckConstraint(
                condition=Q(matches_counted__lte=models.F("matches_considered")),
                name="ratings_ratingreplay_counted_within_considered",
                violation_error_message=_COUNTED_WITHIN_CONSIDERED,
            ),
            # NULL passes: a replay from before the field, or one that the
            # release before stores.
            models.CheckConstraint(
                condition=Q(reasons__contained_by=list(REPLAY_REASONS)),
                name="ratings_ratingreplay_reasons_known",
            ),
        ]

    def __str__(self) -> str:
        return f"Replay as of {self.as_of.isoformat()}"

    def clean(self) -> None:
        # The field's validator skips empty values ([], "", ()), so the
        # mapping check runs here too. {} is allowed.
        if not isinstance(self.net_rating_created, dict):
            raise ValidationError({"net_rating_created": _NET_RATING_CREATED})


class RatingState(_RatingValues):
    """A Player's current Rating in one rating format.

    One row per Player and format. Change it only through
    ``apps.ratings.services.apply_rating()``, which records its history row
    and Audit Event. It is never bulk changed, and deleted only by the
    replay's private removal path (``services._remove_rating()``), when a
    replay no longer produces it; ``delete()`` and ``QuerySet.delete()``
    refuse.

    ``reliability_path`` is the engine's estimate of what would raise
    ``reliability`` (issue #567, ADR 0163), written in the same save as the
    rating it explains. It is guidance, not a rating value, so
    ``RatingHistory`` does not have it. Empty for a rating stored before it,
    until the rating is next updated: by a live update in its format, or by
    a full replay.
    """

    player = models.ForeignKey(
        "players.Player",
        on_delete=models.PROTECT,
        related_name="rating_states",
        error_messages=_PLAYER_MESSAGES,
    )
    reliability_path = models.JSONField(
        null=True,
        blank=True,
        validators=[_valid_reliability_path],
        help_text=(
            "The engine's estimate of what would raise the reliability; empty "
            "for a rating stored before this field"
        ),
    )
    updated_at = models.DateTimeField(auto_now=True)

    objects = RatingStateQuerySet.as_manager()

    class Meta:
        base_manager_name = "objects"
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=("player", "rating_format"),
                name="ratings_ratingstate_one_per_player_and_format",
                violation_error_message=_ONE_STATE,
            ),
            *_value_constraints("ratings_ratingstate"),
        ]

    def __str__(self) -> str:
        # The OPEN Code, never a name.
        return f"{self.player.public_code} {self.rating_format}"

    def clean(self) -> None:
        super().clean()
        # The field's validator skips empty values ({}, [], ""), so they are
        # refused here. None is a rating stored before the field.
        if self.reliability_path is not None and not self.reliability_path:
            raise ValidationError({"reliability_path": _RELIABILITY_PATH})

    def delete(self, *args: Any, **kwargs: Any) -> NoReturn:
        raise RatingStateWriteRefused


class RatingHistory(_RatingValues, _InsertOnlyModel):
    """One change to a Player's Rating in one format, and what caused it.

    A live update names its ``match`` and the engine's change for the
    player (``delta``). A replay row names its ``replay``. The values are
    the rating after the change. A removed row names the replay that no
    longer produced the rating, and holds the values removed. Append-only.
    """

    created_at = models.DateTimeField(default=timezone.now, editable=False)
    player = models.ForeignKey(
        "players.Player",
        on_delete=models.PROTECT,
        related_name="rating_history",
        error_messages=_PLAYER_MESSAGES,
    )
    kind = models.CharField(
        max_length=16, choices=RatingChangeKind, error_messages=CHOICE_MESSAGES
    )
    match = models.ForeignKey(
        "matches.Match",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="rating_history",
        error_messages=_MATCH_MESSAGES,
    )
    replay = models.ForeignKey(
        RatingReplay,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="history",
        error_messages=_REPLAY_MESSAGES,
    )
    delta = models.FloatField(
        null=True,
        blank=True,
        validators=[_finite],
        error_messages=_FLOAT_MESSAGES,
        help_text="The engine's change for this player from the match",
    )

    objects = RatingHistoryQuerySet.as_manager()

    class Meta:
        verbose_name_plural = "rating history"
        ordering = ("created_at", "id")
        base_manager_name = "objects"
        indexes: ClassVar[list[models.Index]] = [
            models.Index(
                fields=["player", "rating_format", "created_at"],
                name="ratings_history_player_idx",
            ),
        ]
        constraints: ClassVar[list[models.BaseConstraint]] = [
            *_value_constraints("ratings_ratinghistory"),
            models.CheckConstraint(
                condition=Q(kind__in=RatingChangeKind.values),
                name="ratings_ratinghistory_kind_valid",
            ),
            models.CheckConstraint(
                condition=Q(
                    kind=RatingChangeKind.LIVE_UPDATE,
                    match__isnull=False,
                    replay__isnull=True,
                )
                | Q(kind=RatingChangeKind.REPLAY, replay__isnull=False)
                | Q(
                    kind=RatingChangeKind.REMOVED,
                    replay__isnull=False,
                    match__isnull=True,
                ),
                name="ratings_ratinghistory_kind_links",
                violation_error_message=_KIND_LINKS,
            ),
            models.CheckConstraint(
                condition=Q(delta__isnull=True) | Q(kind=RatingChangeKind.LIVE_UPDATE),
                name="ratings_ratinghistory_delta_live_only",
                violation_error_message=_DELTA_LIVE_ONLY,
            ),
            models.CheckConstraint(
                condition=Q(delta__isnull=True) | _finite_condition("delta"),
                name="ratings_ratinghistory_delta_finite",
                violation_error_message=_NOT_FINITE,
            ),
            # A redelivered live update must not apply twice.
            models.UniqueConstraint(
                fields=("player", "rating_format", "match"),
                condition=Q(kind=RatingChangeKind.LIVE_UPDATE),
                name="ratings_ratinghistory_one_live_update_per_match",
                violation_error_message=_ONE_LIVE_UPDATE,
            ),
        ]

    def __str__(self) -> str:
        # The OPEN Code, never a name.
        return f"{self.player.public_code} {self.rating_format} {self.kind}"


class EngineSnapshotWriteRefused(RuntimeError):
    """Raised when code tries to delete, bulk insert, or bulk change a snapshot.

    The message is fixed text.
    """

    message: ClassVar[str] = (
        "An engine snapshot changes only through the live update and the replay: it "
        "cannot be bulk inserted, bulk changed, or deleted."
    )

    def __init__(self) -> None:
        super().__init__(self.message)


class EngineSnapshotQuerySet[
    ModelT: "EngineSnapshot" = "EngineSnapshot",
    RowT = ModelT,
](_GuardedQuerySet[ModelT, RowT]):
    """Engine snapshots, never bulk inserted, bulk changed, or deleted."""

    refused = EngineSnapshotWriteRefused

    def bulk_create(self, *args: Any, **kwargs: Any) -> NoReturn:
        self._refuse()


_SNAPSHOT_NOT_MAPPING = "The snapshot must be a mapping."


class EngineSnapshot(models.Model):
    """The engine's whole state that live updates build on (#46, ADR 0027).

    One row per parameter fingerprint, the published parameter set's
    values. ``snapshot`` is ``RatingEngine.to_snapshot()`` output, empty
    until the first live update or replay. It holds Player OPEN Codes and
    their rating states, never a name. Its writers are all in
    ``apps.ratings.services``: the live update
    (``update_ratings_for_match()``), the replay (``replay_ratings()``),
    and the recompute (``recompute_ratings()``, #48). Each locks the row
    first, so they serialize. It is never deleted or
    bulk changed.
    """

    parameter_fingerprint = models.CharField(
        max_length=FINGERPRINT_MAX_LENGTH, unique=True
    )
    config_fingerprint = models.CharField(max_length=FINGERPRINT_MAX_LENGTH)
    config_version = models.CharField(max_length=VERSION_MAX_LENGTH)
    params_version = models.CharField(  # noqa: DJ001 (None as the engine reports it)
        max_length=VERSION_MAX_LENGTH, null=True, blank=True
    )
    engine_version = models.CharField(max_length=VERSION_MAX_LENGTH)
    snapshot = models.JSONField(
        default=dict,
        blank=True,
        help_text="RatingEngine.to_snapshot() output; empty before the first update",
    )
    created_at = models.DateTimeField(default=timezone.now, editable=False)
    updated_at = models.DateTimeField(auto_now=True)

    objects = EngineSnapshotQuerySet.as_manager()

    class Meta:
        base_manager_name = "objects"
        constraints: ClassVar[list[models.BaseConstraint]] = [
            *(
                _not_blank(field, "ratings_enginesnapshot")
                for field in (
                    "parameter_fingerprint",
                    "config_fingerprint",
                    "config_version",
                    "engine_version",
                )
            ),
            _params_version_not_blank("ratings_enginesnapshot"),
        ]

    def __str__(self) -> str:
        return str(self.parameter_fingerprint)

    def clean(self) -> None:
        # The field skips empty values, so the mapping check runs here.
        if not isinstance(self.snapshot, dict):
            raise ValidationError({"snapshot": _SNAPSHOT_NOT_MAPPING})

    def delete(self, *args: Any, **kwargs: Any) -> NoReturn:
        raise EngineSnapshotWriteRefused


class LiveUpdateRefusal(models.Model):
    """A Match the engine refused in a live update (#424, ADR 0069).

    Inserted only by ``update_ratings_for_match()`` when the engine does not
    count the Match (outcome ``rejected``), in the live update's transaction
    under the snapshot row's lock. It records the refusal the engine
    reported and nothing else: no reason text and no rating. One row per
    snapshot row and Match, so a redelivery adds none. The public rating
    status leaves a Match with a refusal on the loaded config's row out of
    the pending age: it waits for the next replay by design. Names no
    Player and holds no personal data.
    """

    snapshot = models.ForeignKey(
        EngineSnapshot, on_delete=models.PROTECT, related_name="refusals"
    )
    match = models.ForeignKey(
        "matches.Match", on_delete=models.CASCADE, related_name="live_update_refusals"
    )
    created_at = models.DateTimeField(default=timezone.now, editable=False)

    class Meta:
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["snapshot", "match"], name="ratings_refusal_snapshot_match_uniq"
            ),
        ]

    def __str__(self) -> str:
        return f"Live update refusal {self.pk}"


class RatingReplayRequest(models.Model):
    """A request for a replay of the Ledger (#47).

    Inserted only through ``apps.ratings.services.request_replay()``, and
    deleted only by the replay (``replay_ratings()``) and the recompute
    (``recompute_ratings()``, #48), each of which takes every pending
    request, so quick successive changes share one replay.
    ``earliest_date`` is the earliest date the change can affect, kept for
    logging only: every replay is a full replay. Names no Player and holds
    no personal data.
    """

    created_at = models.DateTimeField(default=timezone.now, editable=False)
    earliest_date = models.DateField(error_messages=_DATE_MESSAGES)
    reason = models.CharField(
        max_length=16, choices=ReplayReason, error_messages=CHOICE_MESSAGES
    )

    class Meta:
        ordering = ("created_at", "id")
        # The public rating status (#140) reads the oldest pending request.
        indexes: ClassVar[list[models.Index]] = [
            models.Index(fields=["created_at"], name="ratings_request_created_idx"),
        ]
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.CheckConstraint(
                condition=Q(reason__in=ReplayReason.values),
                name="ratings_ratingreplayrequest_reason_valid",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.reason} from {self.earliest_date.isoformat()}"


_PERCENTILE_RANGE = "A percentile is from 0 to 100."


class RatingPercentile(models.Model):
    """A Player's percentile in one official rating (#57, ADR 0109).

    A stat, not a rating: the share of the other players in the format's
    population (``apps.ratings.percentiles.percentile_population``) whose
    stored rating is strictly lower, a whole number from 0 to 100. One row
    per Player and official format, only while the Player is in a
    population of at least the minimum size. Written only by
    ``apps.ratings.percentiles``: ``refresh_percentiles()`` stores the
    changed values and deletes the rest, and
    ``delete_percentiles_for_player()`` deletes a Player's rows for
    Account deletion. Nothing here computes or changes a rating (hard rule
    2). ``refreshed_at`` is when the value was stored.
    """

    player = models.ForeignKey(
        "players.Player",
        on_delete=models.CASCADE,
        related_name="rating_percentiles",
        error_messages=_PLAYER_MESSAGES,
    )
    rating_format = models.CharField(
        max_length=16, choices=OfficialRatingFormat, error_messages=CHOICE_MESSAGES
    )
    percentile = models.PositiveSmallIntegerField(
        validators=[
            MinValueValidator(0, message=_PERCENTILE_RANGE),
            MaxValueValidator(100, message=_PERCENTILE_RANGE),
        ],
        error_messages=_NUMBER_MESSAGES,
    )
    refreshed_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=("player", "rating_format"),
                name="ratings_ratingpercentile_one_per_player_and_format",
            ),
            models.CheckConstraint(
                condition=Q(percentile__gte=0, percentile__lte=100),
                name="ratings_ratingpercentile_percentile_range",
                violation_error_message=_PERCENTILE_RANGE,
            ),
            models.CheckConstraint(
                condition=Q(rating_format__in=OfficialRatingFormat.values),
                name="ratings_ratingpercentile_official_format",
            ),
        ]

    def __str__(self) -> str:
        # The row id and format, never the Player.
        return f"Percentile {self.pk} {self.rating_format}"


class RatingNotice(models.Model):
    """What a Player has not been told yet about their ratings (#58, ADR 0145).

    One row per Player, made at their first rating change that calls for an
    email (``apps.ratings.notices``). ``singles_since`` and
    ``doubles_since`` are the first ``RatingHistory`` row of that official
    rating the Player has not been told about, null when nothing waits, and
    ``waiting_since`` is when the oldest of them was stored. The daily
    sender clears all three. ``sent_on`` is the UTC day of the last email,
    so there is at most one a day. It holds no rating. Account deletion
    deletes it.
    """

    player = models.OneToOneField(
        "players.Player",
        on_delete=models.CASCADE,
        related_name="rating_notice",
        error_messages=_PLAYER_MESSAGES,
    )
    singles_since = models.ForeignKey(
        RatingHistory,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )
    doubles_since = models.ForeignKey(
        RatingHistory,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )
    waiting_since = models.DateTimeField(null=True, blank=True)
    sent_on = models.DateField(null=True, blank=True, error_messages=_DATE_MESSAGES)

    def __str__(self) -> str:
        # The row id, never the Player.
        return f"Rating notice {self.pk}"


class MatchUpdateWriteRefused(RuntimeError):
    """Raised when code tries to change or delete a match update.

    The message is fixed text.
    """

    message: ClassVar[str] = (
        "Match updates change only through the live update and the replay: they "
        "cannot be changed or deleted."
    )

    def __init__(self) -> None:
        super().__init__(self.message)


class MatchUpdateQuerySet[ModelT: "MatchUpdate" = "MatchUpdate", RowT = ModelT](
    _GuardedQuerySet[ModelT, RowT]
):
    """Match updates, never changed, and deleted only all at once by a replay."""

    refused = MatchUpdateWriteRefused

    def delete_all_for_replay(self) -> None:
        """Delete every row, before a full replay stores its own.

        Only ``apps.ratings.services._replace_match_updates()`` calls it, in
        the replay's transaction. It ignores any filter: the rows belong to
        one replay, so they are replaced together.
        """
        models.QuerySet(self.model, using=self.db).delete()


def _share_condition(field: str) -> Q:
    # Postgres orders NaN above every number, so the upper bound refuses it.
    return Q(**{f"{field}__gte": 0, f"{field}__lte": 1})


class MatchUpdate(_InsertOnlyModel):
    """What the engine reported for one Match in one rating format (#55, ADR 0162).

    The values are ``engine_adapter.MatchUpdateValues``'s, never computed
    here (hard rule 2). ``expected_a`` and ``actual_a`` are team A's
    expected and rated share of the points, and ``win_probability_a`` its
    chance to win, empty when the engine cannot give one. ``players`` holds
    each player's rating before and after, delta, and reliability after,
    keyed by OPEN Code. Read it through ``values_for()``, or through one of
    its readers. ``apps.ratings.own_matches`` reads a player's own matches,
    one or many. ``apps.ratings.match_changes`` reads only the signed-in
    player's own change for each match of a page: never give another Account
    these changes (ADR 0166). ``apps.ratings.peaks`` reads a player's peaks:
    a peak counts every match that left the player with a high enough
    reliability (#866), also one with a hidden player, or it would be too
    low, and it returns nothing about the other players.
    ``apps.insights.community`` reads the chances of every counted match for
    the prediction charts, and never ``players`` (ADR 0164). A mixed, men's,
    or women's doubles Match has a row in its own format and one in overall
    ``doubles``.

    The rows are derived from the current Ledger, and are not part of it.
    Every full replay deletes them all and stores its own, in its
    transaction, so a voided Match has none after it. A live update adds
    the rows of its Match with ``replay`` empty, until the next replay
    replaces them. Its writers are both in ``apps.ratings.services``. The
    category row names the players' gender divisions (ADR 0024), and
    ``players`` holds every player's rating: check who may see them before
    showing either.
    """

    refused = MatchUpdateWriteRefused

    match = models.ForeignKey(
        "matches.Match",
        on_delete=models.CASCADE,
        related_name="rating_updates",
        # No database foreign key: its check would lock every counted Match
        # FOR KEY SHARE when a replay commits, which waits for, and can
        # deadlock with, the workflow's Match locks. A replay never locks a
        # Match row, and a Match is never deleted.
        db_constraint=False,
        # The unique constraint's index covers it.
        db_index=False,
    )
    replay = models.ForeignKey(
        RatingReplay,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
        # Nothing reads by replay, and every row of a replay goes at once.
        db_index=False,
    )
    rating_format = models.CharField(
        max_length=16, choices=RatingFormat, error_messages=CHOICE_MESSAGES
    )
    expected_a = models.FloatField(error_messages=_FLOAT_MESSAGES)
    actual_a = models.FloatField(error_messages=_FLOAT_MESSAGES)
    win_probability_a = models.FloatField(
        null=True, blank=True, error_messages=_FLOAT_MESSAGES
    )
    players = models.JSONField(
        help_text="Each player's values from the engine, by OPEN Code"
    )

    objects = MatchUpdateQuerySet.as_manager()

    class Meta:
        base_manager_name = "objects"
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=("match", "rating_format"),
                name="ratings_matchupdate_one_per_match_and_format",
            ),
            models.CheckConstraint(
                condition=Q(rating_format__in=RatingFormat.values),
                name="ratings_matchupdate_rating_format_valid",
            ),
            *(
                models.CheckConstraint(
                    condition=_share_condition(field),
                    name=f"ratings_matchupdate_{field}_range",
                )
                for field in ("expected_a", "actual_a")
            ),
            models.CheckConstraint(
                condition=Q(win_probability_a__isnull=True)
                | _share_condition("win_probability_a"),
                name="ratings_matchupdate_win_probability_a_range",
            ),
        ]

    def __str__(self) -> str:
        # The Match's OPEN Code, never a Player.
        return f"{self.match.public_code} {self.rating_format}"

    @property
    def provisional(self) -> bool:
        """True for a live update's row, until a replay replaces it (hard rule 3)."""
        return self.replay_id is None

    def values_for(self, code: str) -> PlayerMatchValues:
        """The values of the player with OPEN Code ``code``, who played in the Match."""
        return PlayerMatchValues(**self.players[code])
