"""Matches: the games two teams played, who played them, and who sent them.

A Match is one entry in the match ledger (CONTEXT.md, Match and Ledger).
The ledger is append-only (CLAUDE.md, hard rule 3): a counted match is
never edited in place or deleted. A correction is a new record that
references the old one. The workflow services in ``apps.matches.workflow``
make every change, with their Audit Events.

The ORM guards the ledger (``MatchImmutable``): no Match, Match
Participant, Game, Match Confirmation, Match Vouch, or Submission Batch
can be deleted; an existing Match can be saved only with
``update_fields=["status"]``; the other five are inserted once and never
saved again; and ``QuerySet.update``, ``delete``, ``bulk_update``, and an
upsert through ``bulk_create`` raise on all six, through the default and
the base manager. Raw SQL and raw saves
(``loaddata``) are not guarded.

These models enforce only what a database constraint can: the allowed
values of each choice, one submitter, a ``played_at`` that agrees with its
local date, external IDs unique per Partner Application, at most
``MAX_GAMES`` games, no negative scores, and one Match that is not voided per
fingerprint. Score validation (the win-by margin and score cap, team size per format, games that
decide the match) is ``apps.matches.services.validate_match``, duplicate
detection is ``apps.matches.services.record_match``, and confirmation and
status changes are ``apps.matches.workflow``. Which matches count is
``MatchQuerySet.counted``. A possible duplicate is held for review as a
``MatchFlag``, so reviewing it (#40) writes a flag row, never the Match:
an open ``possible_duplicate`` flag holds its matches from counting. An
``unusual_submission`` flag (#206) is a signal only: it holds nothing,
and the match counts at once.

``ScoringType`` values equal ``open_engine.ScoringType``'s and
``GameTarget`` values equal the points in the engine's ``ALL_GAME_FORMATS``,
so the engine adapter (``apps.ratings.engine_adapter``) maps them
directly. ``MatchFormat`` holds only the two base values of
``open_engine.RatingFormat``: the engine adapter derives the doubles
categories (mixed, men's, women's) from the players. ``MatchStatus``, ``BestOf``, and ``Team``
have no engine enum. ``MatchType`` values equal ``open_engine.MatchType``'s.
Each Match stores its match type when it is recorded: the Event's kind,
``rec_verified`` for a Club with no Event, or ``self_reported`` for neither
(decision F1 in #1, ADR 0035). A direct match (no Event, sent by an
application with direct authority, ADR 0128, #555) stores the app's label,
one of ``DIRECT_MATCH_TYPES``, with or without a Club. A check
constraint ties it to the Event and Club links, and the ledger guard keeps it from changing, so a later change
of the Event's kind moves only matches recorded after it. A correction
copies the type of the match it corrects.

A ``ResultsFile`` is an uploaded CSV results file and its report (#71). It
is not a ledger row and has no ledger guard: only
``apps.matches.results_files`` creates and changes it.
"""

import datetime
from collections.abc import Callable, Collection, Iterable
from datetime import UTC, timedelta
from typing import Any, ClassVar, NoReturn, Self

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models, transaction
from django.db.models import (
    DateField,
    DateTimeField,
    DurationField,
    Exists,
    ExpressionWrapper,
    F,
    Func,
    OuterRef,
    Q,
    Value,
)
from django.db.models.functions import Cast
from django.utils import timezone

from apps.clubs.models import _CleanedTextModel, _LinkMessagesModel
from apps.events.models import CHOICE_MESSAGES
from apps.public_ids.codes import CodeType

# Shared limits, defined once. Score validation (services.py) imports them.
MAX_GAMES = 5
# The largest number an Organizer gives a match in its results file (#712).
MAX_MATCH_NUMBER = 999_999
MIN_UTC_OFFSET_MINUTES = -720
MAX_UTC_OFFSET_MINUTES = 840

# Every character Python's str.isspace() is true for, so the database check
# agrees with the model's str.strip(). Postgres \s depends on the database
# locale and misses some of them. Listed one by one, since a bracket range
# may depend on the collation.
WHITESPACE_CODE_POINTS: tuple[int, ...] = (
    *range(0x0009, 0x000D + 1),
    *range(0x001C, 0x001F + 1),
    0x0020,
    0x0085,
    0x00A0,
    0x1680,
    *range(0x2000, 0x200A + 1),
    0x2028,
    0x2029,
    0x202F,
    0x205F,
    0x3000,
)
_WHITESPACE_CLASS = "[" + "".join(chr(point) for point in WHITESPACE_CODE_POINTS) + "]"

# Messages never include the submitted value (CLAUDE.md, API). Django's
# defaults for these keys do.
_NUMBER_MESSAGES = {"invalid": "Enter a whole number."}
_INTEGER_CHOICE_MESSAGES = {**CHOICE_MESSAGES, **_NUMBER_MESSAGES}
_SCORE_CAP_ABOVE_TARGET = "The score cap must be above the game target."
_DATE_MESSAGE = "Enter a valid date in YYYY-MM-DD format."
_DATE_MESSAGES = {"invalid": _DATE_MESSAGE, "invalid_date": _DATE_MESSAGE}
_DATETIME_MESSAGE = "Enter a valid date and time."
_DATETIME_MESSAGES = {
    "invalid": _DATETIME_MESSAGE,
    "invalid_date": _DATE_MESSAGE,
    "invalid_datetime": _DATETIME_MESSAGE,
}
# Django's default names the submitted row id.
_EVENT_MESSAGES = {"invalid": "Choose an existing event."}
_CLUB_MESSAGES = {"invalid": "Choose an existing club."}
_MATCH_MESSAGES = {"invalid": "Choose an existing match."}
_PLAYER_MESSAGES = {"invalid": "Choose an existing player."}
_USER_MESSAGES = {"invalid": "Choose an existing account."}
_APPLICATION_MESSAGES = {"invalid": "Choose an existing partner application."}
_BATCH_MESSAGES = {"invalid": "Choose an existing submission batch."}
_FLAG_MESSAGES = {"invalid": "Choose an existing flag."}

_ONE_SUBMITTER = "A match has exactly one submitter: an account or an application."
_BATCH_ONE_SUBMITTER = (
    "A submission batch has exactly one submitter: an account or an application."
)
_ONE_VOUCHER = "A vouch has exactly one voucher: an account or an application."
_EXTERNAL_ID_NEEDS_APPLICATION = (
    "Only a match submitted by a partner application can have an external ID."
)
_MATCH_NUMBER_NEEDS_ORGANIZER = "Only an organizer's match has a match number."
_MATCH_NUMBER_RANGE = f"A match number is from 1 to {MAX_MATCH_NUMBER}."
_EXTERNAL_ID_TAKEN = "This application already submitted a match with this external ID."
_PLAYED_AT_NEEDS_OFFSET = (
    "Give the UTC offset where the match was played with the time played."
)
_OFFSET_NEEDS_PLAYED_AT = (
    "Give the time played with the UTC offset where the match was played."
)
_PLAYED_AT_NAIVE = "Give the time played with its time zone."
_PLAYED_AT_OUT_OF_RANGE = "Enter a time played within the supported dates."
_LOCAL_DATE = "The date played must be the local date of the time played."
_RATING_FORMAT_FITS = "The rating format must fit the format."
_MATCH_TYPE_FITS = "The match type must fit the match's event and club."

# played_at shifted to local time where the match was played, as a date. Postgres keeps a
# timestamptz in UTC and drops its offset, so the offset is stored apart.
# The explicit AT TIME ZONE makes the result independent of the session's
# time zone. (TruncDate's tzinfo cannot be written to a migration.)
_PLAYED_AT_UTC = Func(
    F("played_at"),
    template="(%(expressions)s AT TIME ZONE 'UTC')",
    output_field=DateTimeField(),
)
_LOCAL_PLAYED_ON = Cast(
    _PLAYED_AT_UTC
    + ExpressionWrapper(
        F("played_at_utc_offset") * Value(timedelta(minutes=1)),
        output_field=DurationField(),
    ),
    output_field=DateField(),
)


class MatchImmutable(RuntimeError):
    """Raised when code tries to change or delete a ledger row.

    The message is fixed text.
    """

    message: ClassVar[str] = (
        "The match ledger is append-only: a match, its players, its games, "
        "its confirmations, its vouches, and submission batches cannot be "
        "changed or deleted."
    )

    def __init__(self) -> None:
        super().__init__(self.message)


# The model and the row are type parameters in each subclass too: django-stubs
# keeps the fields that ``annotate()`` adds in them, and loses them without.
class LedgerQuerySet[LedgerModelT: models.Model, RowT = LedgerModelT](
    models.QuerySet[LedgerModelT, RowT]
):
    """Refuses bulk changes and deletes of ledger rows before any SQL runs.

    ``bulk_create`` still inserts, but an upsert (``update_conflicts``) is
    refused, since it would update an existing row.
    """

    def update(self, **kwargs: Any) -> NoReturn:
        raise MatchImmutable

    def delete(self) -> NoReturn:
        raise MatchImmutable

    def bulk_update(self, *args: Any, **kwargs: Any) -> NoReturn:
        raise MatchImmutable

    def bulk_create(
        self,
        objs: Iterable[LedgerModelT],
        batch_size: int | None = None,
        ignore_conflicts: bool = False,
        update_conflicts: bool = False,
        update_fields: Collection[str] | None = None,
        unique_fields: Collection[str] | None = None,
    ) -> list[LedgerModelT]:
        if update_conflicts:
            raise MatchImmutable
        return super().bulk_create(
            objs,
            batch_size=batch_size,
            ignore_conflicts=ignore_conflicts,
            update_fields=update_fields,
            unique_fields=unique_fields,
        )


class _InsertOnlyModel(models.Model):
    """A ledger row that is inserted once and never saved again or deleted.

    Only a new instance with no primary key may be saved, as a plain
    insert. Raw writes (``loaddata``, raw SQL) skip this.
    """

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
            raise MatchImmutable
        super().save_base(
            raw=raw,
            force_insert=force_insert,
            force_update=force_update,
            using=using,
            update_fields=update_fields,
        )

    def delete(self, *args: Any, **kwargs: Any) -> NoReturn:
        raise MatchImmutable


def player_report_q(prefix: str = "") -> Q:
    """The player reports: no Event, no Club, ``self_reported``, from an
    Account (#712). Any other match is a trusted match: a verified
    Organizer's or an application's. ``prefix`` is a lookup path to the
    Match, such as ``"duplicate_of__"``, or empty for a Match queryset.
    """
    return Q(
        **{
            f"{prefix}event__isnull": True,
            f"{prefix}club__isnull": True,
            f"{prefix}match_type": MatchType.SELF_REPORTED,
            f"{prefix}submitted_by_user__isnull": False,
        }
    )


def open_duplicate_flags() -> "models.QuerySet[MatchFlag]":
    """The open ``possible_duplicate`` flags."""
    return MatchFlag.objects.filter(
        reason=FlagReason.POSSIBLE_DUPLICATE, resolved_at__isnull=True
    )


def twin_flag_q(report: str, trusted: str) -> Q:
    """For a queryset of open ``possible_duplicate`` flags: the flag links a
    player report (its ``report`` side) and its twin, a trusted match that
    is not voided and has the same scores (``"match"`` and
    ``"duplicate_of"``, either way round).

    The two are one match, told twice (#712, ADR 0148). Blank fingerprints
    are never the same scores. ``MatchFlag.twins`` is the same rule for one
    flag in Python.
    """
    return (
        player_report_q(f"{report}__")
        & ~player_report_q(f"{trusted}__")
        & ~Q(**{f"{trusted}__status": MatchStatus.VOIDED})
        & Q(**{f"{report}__fingerprint": F(f"{trusted}__fingerprint")})
        & ~Q(**{f"{report}__fingerprint": ""})
    )


def told_again_q(ref: str = "pk") -> Q:
    """True when the Match that ``ref`` names is a player report told again:
    an open flag links it to its twin (``twin_flag_q``). ``ref`` is a field
    of the filtered queryset, such as ``"duplicate_of_id"``.

    The twin stands for both, so a report told again never counts, holds no
    other match, refuses no trusted sender's match, and is voided by the
    hold period only while a twin counts. It is worked out each time, never
    stored: once no twin is left, the report is an ordinary one again, and
    its other flags, which stayed open, hold again.
    """
    flags = open_duplicate_flags()
    return Q(
        Exists(flags.filter(twin_flag_q("match", "duplicate_of"), match=OuterRef(ref)))
    ) | Q(
        Exists(
            flags.filter(
                twin_flag_q("duplicate_of", "match"), duplicate_of=OuterRef(ref)
            )
        )
    )


def holding_flag_q(held: str, other: str) -> Q:
    """The hold rule, for a queryset of open ``possible_duplicate`` flags:
    the flag holds its match on the ``held`` side because of the one on the
    ``other`` side (``"match"`` and ``"duplicate_of"``, either way round).

    It does unless the other match is voided (ADR 0013), or is a player
    report that lets the held one off (#712, ADR 0148): a report told again
    (``told_again_q``) holds nothing, and one that is not confirmed holds no
    trusted match. So a player's report never stops a trusted match from
    counting until a player on each team confirmed it with other scores,
    and a match told by both counts once, as the trusted one.

    Every query that asks what a flag holds uses it, ``counted()`` first.
    ``MatchFlag.holds`` is the same rule for one flag in Python, for matches
    that are not stored (#760). A test compares the two, and there is no
    other copy.
    """
    let_off = told_again_q(f"{other}_id") | (
        player_report_q(f"{other}__")
        & ~player_report_q(f"{held}__")
        & ~Q(**{f"{other}__status": MatchStatus.CONFIRMED})
    )
    return ~Q(**{f"{other}__status": MatchStatus.VOIDED}) & ~let_off


def asking_flag_q(held: str, other: str) -> Q:
    """``holding_flag_q``, for the flags that ask the ``held`` side's players
    to vouch: none for a player report told again, and none between a
    trusted match and a report that is not confirmed.

    The flag is not what stops such a report from counting: its twin counts
    in its place, or it waits for its players, and the trusted match is not
    held. So nobody is told of a hold, or asked to end it, until the report
    is confirmed and has no twin. Two reports hold each other whatever
    their status, so each is told at once.
    """
    waits = player_report_q(f"{held}__") & (
        told_again_q(f"{held}_id")
        | (
            ~Q(**{f"{held}__status": MatchStatus.CONFIRMED})
            & ~player_report_q(f"{other}__")
        )
    )
    return holding_flag_q(held, other) & ~waits


def flagged_by(
    flags: "models.QuerySet[MatchFlag]", rule: "Callable[[str, str], Q]"
) -> Q:
    """True for a Match (``OuterRef("pk")``) that one of ``flags`` holds by
    ``rule``, ``holding_flag_q`` or ``asking_flag_q``.

    ``flags`` are open ``possible_duplicate`` flags, maybe narrowed
    further. One ``Exists`` for each side of a flag, so a list filtered by
    it gets no extra join.
    """
    return Exists(
        flags.filter(rule("match", "duplicate_of"), match=OuterRef("pk"))
    ) | Exists(flags.filter(rule("duplicate_of", "match"), duplicate_of=OuterRef("pk")))


def holding_flags(flags: "models.QuerySet[MatchFlag]") -> Q:
    """``flagged_by`` for the hold rule: what keeps a Match from counting."""
    return flagged_by(flags, holding_flag_q)


class MatchQuerySet[ModelT: "Match" = "Match", RowT = ModelT](
    LedgerQuerySet[ModelT, RowT]
):
    """Matches, with the ledger guard."""

    def counted(self) -> Self:
        """The matches that count toward ratings.

        A match counts when it is confirmed and no open (unresolved)
        ``possible_duplicate`` flag holds it, as ``match`` or as
        ``duplicate_of`` (``holding_flag_q``). This is ADR 0011's hold,
        refined so that a voided match (expired or corrected) stops holding
        the other one, a player's report holds a trusted match only once it
        is confirmed with other scores (ADR 0148), a report told again
        holds nothing, and neither does a resolved flag.
        """
        return self.filter(status=MatchStatus.CONFIRMED).exclude(
            holding_flags(open_duplicate_flags())
        )


class MatchParticipantQuerySet[
    ModelT: "MatchParticipant" = "MatchParticipant",
    RowT = ModelT,
](LedgerQuerySet[ModelT, RowT]):
    """Match Participants, with the ledger guard."""


class GameQuerySet[ModelT: "Game" = "Game", RowT = ModelT](
    LedgerQuerySet[ModelT, RowT]
):
    """Games, with the ledger guard."""


class MatchConfirmationQuerySet[
    ModelT: "MatchConfirmation" = "MatchConfirmation",
    RowT = ModelT,
](LedgerQuerySet[ModelT, RowT]):
    """Match Confirmations, with the ledger guard."""


class SubmissionBatchQuerySet[
    ModelT: "SubmissionBatch" = "SubmissionBatch",
    RowT = ModelT,
](LedgerQuerySet[ModelT, RowT]):
    """Submission Batches, with the ledger guard."""


class MatchVouchQuerySet[ModelT: "MatchVouch" = "MatchVouch", RowT = ModelT](
    LedgerQuerySet[ModelT, RowT]
):
    """Match Vouches, with the ledger guard."""


class MatchFormat(models.TextChoices):
    """Singles or doubles.

    The values are the two base values of ``open_engine.RatingFormat``. The
    engine's doubles categories (mixed, men's, women's) are not stored here:
    the engine adapter (``apps.ratings.engine_adapter``) derives them from
    the players.
    """

    SINGLES = "singles", "Singles"
    DOUBLES = "doubles", "Doubles"


class RatingFormat(models.TextChoices):
    """The rating pool a Match counts in (ADR 0024).

    The values are ``open_engine.RatingFormat``'s. ``record_match`` stores
    one per Match from the players' gender divisions when the match is
    recorded (``apps.matches.services.derive_rating_format``), and it never
    changes afterward. A singles match is ``singles``; a doubles match is
    one of the four doubles values.
    """

    SINGLES = "singles", "Singles"
    DOUBLES = "doubles", "Doubles"
    MIXED_DOUBLES = "mixed_doubles", "Mixed doubles"
    DOUBLES_MEN = "doubles_men", "Men's doubles"
    DOUBLES_WOMEN = "doubles_women", "Women's doubles"


# ADR 0103. Not a model field, so it needs no migration.
class OfficialRatingFormat(models.TextChoices):
    """The two official OPEN ratings: singles and overall doubles.

    Mixed, men's, and women's doubles are category stats.
    """

    SINGLES = "singles", "Singles"
    DOUBLES = "doubles", "Doubles"


# The values of the official ratings (ADR 0103).
OFFICIAL_RATING_FORMATS: frozenset[str] = frozenset(OfficialRatingFormat.values)


# The rating formats each format allows.
RATING_FORMATS_BY_FORMAT: dict[str, frozenset[str]] = {
    MatchFormat.SINGLES: frozenset({RatingFormat.SINGLES}),
    MatchFormat.DOUBLES: frozenset(
        {
            RatingFormat.DOUBLES,
            RatingFormat.MIXED_DOUBLES,
            RatingFormat.DOUBLES_MEN,
            RatingFormat.DOUBLES_WOMEN,
        }
    ),
}


class MatchType(models.TextChoices):
    """The match type a Match counts as (ADR 0024, ADR 0035).

    The values are ``open_engine.MatchType``'s. ``record_match`` stores one
    per Match when it is recorded (``apps.matches.services.draft_match``):
    the Event's kind, ``rec_verified`` for a Club with no Event, and
    ``self_reported`` for neither. A direct match stores the app's label
    (``DirectMatchType``, ADR 0128). It never changes afterward, so a later
    change of an Event's kind moves only matches recorded after it. A
    correction (``edit_match``) copies the type of the match it corrects.
    """

    TOURNAMENT = "tournament", "Tournament"
    LEAGUE = "league", "League"
    REC_VERIFIED = "rec_verified", "Verified rec play"
    SELF_REPORTED = "self_reported", "Self-reported"


# The match types a Match with an Event allows: the Event kinds.
EVENT_MATCH_TYPES: tuple[str, ...] = (
    MatchType.TOURNAMENT,
    MatchType.LEAGUE,
    MatchType.REC_VERIFIED,
)


class DirectMatchType(models.TextChoices):
    """The match types an app labels a direct match with (ADR 0128, #555).

    A direct match has no Event and an application submitter with direct
    authority. The app's label is trusted: any of these, with or without a
    Club. ``self_reported`` is never one, since the engine needs player
    confirmations for it (ADR 0024). The values and labels equal
    ``MatchType``'s.
    """

    TOURNAMENT = "tournament", "Tournament"
    LEAGUE = "league", "League"
    REC_VERIFIED = "rec_verified", "Verified rec play"


# The match types a direct match allows: the app's labels.
DIRECT_MATCH_TYPES: tuple[str, ...] = (
    MatchType.TOURNAMENT,
    MatchType.LEAGUE,
    MatchType.REC_VERIFIED,
)


def direct_match_q() -> Q:
    """The direct matches (ADR 0128, #555), for a ``Match`` queryset: no
    Event and an application submitter.

    Direct authority is not part of it: it decides who may submit, change,
    or void one (``apps.matches.permissions``), not what one is. An older
    application match with no Event and the ``self_reported`` type, which
    only a raw write or a test factory makes, matches it too. The ledger
    rules that use this test (``record_match``'s duplicate refusal, the
    unusual submission counts, player-level vouching, and ``edit_match``
    and ``void_match``'s lock on the application) are the safe side for
    such a row: it never counts at once, is never confirmed by a
    duplicate, and is vouched for by its players, as a self-reported
    match is. Only the app's right to change or void one also needs one
    of ``DIRECT_MATCH_TYPES`` (``permissions._application_changes``), so
    the app never edits or voids such an older row; ``edit_match`` and
    ``void_match`` reach their own direct test only after that check.
    """
    return Q(event__isnull=True, submitted_by_application__isnull=False)


def source_match_type(*, has_event: bool, has_club: bool) -> MatchType | None:
    """The one match type a Match without an Event allows, from its Club.

    None for a Match with an Event: its type is the Event's kind, one of
    ``EVENT_MATCH_TYPES``. A direct match (``direct_match_q``) may instead
    store one of ``DIRECT_MATCH_TYPES`` (``Match._match_type_fits``).
    """
    if has_event:
        return None
    return MatchType.REC_VERIFIED if has_club else MatchType.SELF_REPORTED


class MatchStatus(models.TextChoices):
    """Where a Match is in confirmation.

    Only ``record_match`` (the initial status) and the services in
    ``apps.matches.workflow`` set it.
    """

    PENDING = "pending", "Pending"
    CONFIRMED = "confirmed", "Confirmed"
    DISPUTED = "disputed", "Disputed"
    VOIDED = "voided", "Voided"


class ScoringType(models.TextChoices):
    """How points are scored. The values are ``open_engine.ScoringType``'s."""

    SIDE_OUT = "side_out", "Side-out"
    RALLY = "rally", "Rally"


class BestOf(models.IntegerChoices):
    """How many games a Match is played to (decision F15 in #1)."""

    ONE = 1, "Best of 1"
    THREE = 3, "Best of 3"
    FIVE = 5, "Best of 5"


class GameTarget(models.IntegerChoices):
    """The points a game is played to (decision F15 in #1).

    The values are the points in the engine's ``ALL_GAME_FORMATS``.
    """

    ELEVEN = 11, "11 points"
    FIFTEEN = 15, "15 points"
    TWENTY_ONE = 21, "21 points"


class WinBy(models.IntegerChoices):
    """The margin a game is won by (#564). The engine's ``GameFormat.win_by``."""

    ONE = 1, "Win by 1"
    TWO = 2, "Win by 2"


class Team(models.TextChoices):
    """One side of a Match."""

    A = "A", "Team A"
    B = "B", "Team B"


class SubmissionBatch(_LinkMessagesModel, _InsertOnlyModel):
    """The matches one submitter sent in one upload (#205, CONTEXT.md).

    A batch path (a CSV upload, #71, or a bulk API request, #72) creates
    one batch and passes it to ``record_match`` for each match, which sets
    ``Match.submission_batch``. A moderator can then void every match of
    the batch at once (``apps.matches.workflow.void_submission_batch``),
    found by this link, never by a time range.

    Exactly one of ``submitted_by_user`` and ``submitted_by_application``
    is set, and ``record_match`` refuses a batch whose submitter is not the
    match's. ``event`` and ``club`` are optional: when set, every match of
    the batch has that Event or Club. Like the ledger rows, a batch is
    inserted once and never changed or deleted (``MatchImmutable``). It has
    no OPEN Code: no API shows it.

    ``expected_size`` is how many matches the batch path means to record
    (a CSV upload's number of match rows), so the unusual submission rule
    for large batches flags every match from the first (#206, ADR 0049).
    It is the one exception to the guard: it may be given at insert, or
    set once later with ``set_expected_size()`` (a save with
    ``update_fields=["expected_size"]`` and nothing else) while the stored
    value is empty. Every other change, a second set, a full save, and
    ``QuerySet.update`` stay refused.
    """

    submitted_by_user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="submission_batches",
        error_messages=_USER_MESSAGES,
    )
    submitted_by_application = models.ForeignKey(
        settings.OAUTH2_PROVIDER_APPLICATION_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="submission_batches",
        error_messages=_APPLICATION_MESSAGES,
    )
    event = models.ForeignKey(
        "events.Event",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="submission_batches",
        error_messages=_EVENT_MESSAGES,
    )
    club = models.ForeignKey(
        "clubs.Club",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="submission_batches",
        error_messages=_CLUB_MESSAGES,
    )
    created_at = models.DateTimeField(auto_now_add=True)
    expected_size = models.PositiveIntegerField(
        null=True, blank=True, error_messages=_NUMBER_MESSAGES
    )

    objects = SubmissionBatchQuerySet.as_manager()

    class Meta:
        verbose_name_plural = "submission batches"
        # Django's internal queries use the base manager, so it must be the
        # guarded one too.
        base_manager_name = "objects"
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.CheckConstraint(
                condition=(
                    Q(submitted_by_user__isnull=False)
                    & Q(submitted_by_application__isnull=True)
                )
                | (
                    Q(submitted_by_user__isnull=True)
                    & Q(submitted_by_application__isnull=False)
                ),
                name="matches_submissionbatch_one_submitter",
                violation_error_message=_BATCH_ONE_SUBMITTER,
            ),
            models.CheckConstraint(
                condition=Q(expected_size__isnull=True) | Q(expected_size__gte=1),
                name="matches_submissionbatch_expected_size_positive",
                violation_error_message="A batch expects at least one match.",
            ),
        ]

    def __str__(self) -> str:
        # Never the submitter: an Account's __str__ is its email.
        return f"Submission batch {self.pk}"

    def save_base(
        self,
        raw: bool = False,
        force_insert: bool | tuple[models.base.ModelBase, ...] = False,
        force_update: bool = False,
        using: str | None = None,
        update_fields: Iterable[str] | None = None,
    ) -> None:
        if update_fields is None or set(update_fields) != {"expected_size"}:
            super().save_base(
                raw=raw,
                force_insert=force_insert,
                force_update=force_update,
                using=using,
                update_fields=update_fields,
            )
            return
        # The set-once exception: only the size, only on a stored batch,
        # only while the stored size is empty, read under the row's lock.
        # FOR NO KEY UPDATE: the size is no key, so Match inserts that
        # point at the batch (FOR KEY SHARE at their foreign key check)
        # are not blocked.
        if (
            raw
            or force_insert
            or self._state.adding
            or self.pk is None
            or self.expected_size is None
        ):
            raise MatchImmutable
        with transaction.atomic(using=using):
            stored = (
                SubmissionBatch.objects.using(using)
                .select_for_update(no_key=True)
                .filter(pk=self.pk)
                .values_list("expected_size", flat=True)
            )
            if list(stored) != [None]:
                raise MatchImmutable
            models.Model.save_base(
                self,
                force_update=True,
                using=using,
                update_fields=["expected_size"],
            )

    def set_expected_size(self, size: int) -> None:
        """Set how many matches this stored batch expects, once.

        Raises ``ValueError`` for a size below 1 and ``MatchImmutable``
        for an unsaved batch or one whose stored size is already set.
        """
        if isinstance(size, bool) or not isinstance(size, int) or size < 1:
            raise ValueError("A batch expects at least one match.")
        previous = self.expected_size
        self.expected_size = size
        try:
            self.save(update_fields=["expected_size"])
        except MatchImmutable:
            self.expected_size = previous
            raise


class Match(_LinkMessagesModel, _CleanedTextModel):
    """One match in the ledger (CONTEXT.md, Match).

    Exactly one of ``submitted_by_user`` and ``submitted_by_application`` is
    set. ``external_id`` is the submitting application's own id for the
    match, so only an application's match has one.

    ``played_at`` and ``played_at_utc_offset`` are both set or both empty.
    The offset is minutes east of UTC where the match was played, and
    ``played_at`` shifted by it falls on ``played_on``.

    ``location`` is the place's name, such as a court or park. It is never a
    street address or an exact location (ADR 0009).
    """

    public_code_type = CodeType.MATCH
    TEXT_FIELDS: ClassVar[tuple[str, ...]] = (
        "external_id",
        "location",
        "event_label",
        "bracket_label",
    )

    format = models.CharField(
        max_length=10, choices=MatchFormat, error_messages=CHOICE_MESSAGES
    )
    # Set once at creation from the players' gender divisions (ADR 0024).
    # The default is the only value a singles match allows; a doubles match
    # left at it fails the check constraint below.
    rating_format = models.CharField(
        max_length=16,
        choices=RatingFormat,
        default=RatingFormat.SINGLES,
        error_messages=CHOICE_MESSAGES,
    )
    # Set once at creation from the Event's kind, or the Club (ADR 0024,
    # ADR 0035). A check constraint ties it to the Event and Club links.
    match_type = models.CharField(
        max_length=16,
        choices=MatchType,
        default=MatchType.SELF_REPORTED,
        error_messages=CHOICE_MESSAGES,
    )
    event = models.ForeignKey(
        "events.Event",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="matches",
        error_messages=_EVENT_MESSAGES,
    )
    club = models.ForeignKey(
        "clubs.Club",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="matches",
        error_messages=_CLUB_MESSAGES,
    )
    played_on = models.DateField(error_messages=_DATE_MESSAGES)
    played_at = models.DateTimeField(
        null=True, blank=True, error_messages=_DATETIME_MESSAGES
    )
    played_at_utc_offset = models.SmallIntegerField(
        null=True,
        blank=True,
        validators=[
            MinValueValidator(MIN_UTC_OFFSET_MINUTES),
            MaxValueValidator(MAX_UTC_OFFSET_MINUTES),
        ],
        error_messages=_NUMBER_MESSAGES,
        help_text="Minutes east of UTC where the match was played",
    )
    sequence = models.PositiveIntegerField(default=0, error_messages=_NUMBER_MESSAGES)
    status = models.CharField(
        max_length=10,
        choices=MatchStatus,
        default=MatchStatus.PENDING,
        error_messages=CHOICE_MESSAGES,
    )
    # Set once at creation by record_match() and edit_match(): True when
    # the match was recorded while its Event's Organizer was in its trial
    # (#371, ADR 0064). Such a match counts only once a player on each team
    # confirms it or a moderator releases it, never on the Organizer's own
    # confirmation.
    organizer_trial = models.BooleanField(
        default=False,
        editable=False,
        help_text="Recorded during its Organizer's trial, set only at creation",
    )
    # Set once at creation by record_match() and edit_match(): True for a
    # direct match recorded while its application was in its trial (#557,
    # ADR 0128), for a correction of one or of a disputed direct match, and
    # for one that repeats a result of the application's that rests on its
    # players (services.repeats_unsettled, #558). Such a match counts only once
    # a player on each team confirms it. A moderator may release only one
    # recorded in the trial, never a correction or a repeat (#558).
    # db_default keeps inserts from code that predates the column working.
    application_trial = models.BooleanField(
        default=False,
        db_default=False,
        editable=False,
        help_text="Recorded during its application's trial, set only at creation",
    )
    best_of = models.PositiveSmallIntegerField(
        choices=BestOf, error_messages=_INTEGER_CHOICE_MESSAGES
    )
    game_target = models.PositiveSmallIntegerField(
        choices=GameTarget,
        default=GameTarget.ELEVEN,
        error_messages=_INTEGER_CHOICE_MESSAGES,
    )
    # The win-by margin and the optional score cap (#564). db_default keeps
    # inserts from code that predates the column working.
    win_by = models.PositiveSmallIntegerField(
        choices=WinBy,
        default=WinBy.TWO,
        db_default=WinBy.TWO,
        error_messages=_INTEGER_CHOICE_MESSAGES,
    )
    score_cap = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        error_messages=_NUMBER_MESSAGES,
        help_text="The score a game ends at whatever the margin, or empty for none",
    )
    scoring_type = models.CharField(
        max_length=10,
        choices=ScoringType,
        default=ScoringType.SIDE_OUT,
        error_messages=CHOICE_MESSAGES,
    )
    submitted_by_user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="submitted_matches",
        error_messages=_USER_MESSAGES,
    )
    submitted_by_application = models.ForeignKey(
        settings.OAUTH2_PROVIDER_APPLICATION_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="submitted_matches",
        error_messages=_APPLICATION_MESSAGES,
    )
    external_id = models.CharField(max_length=128, blank=True, default="")
    location = models.CharField(
        max_length=200,
        blank=True,
        default="",
        help_text="The place's name, such as a court or park. Never a street address.",
    )
    event_label = models.CharField(max_length=200, blank=True, default="")
    bracket_label = models.CharField(max_length=200, blank=True, default="")
    fingerprint = models.CharField(
        max_length=64,
        blank=True,
        default="",
        editable=False,
        help_text=(
            "SHA-256 hex digest of the teams, date played, and game scores, "
            "set by record_match()"
        ),
    )
    # Set once at creation, under the lineup lock (#712, ADR 0148): 0 for
    # the first match with this fingerprint, else one more than the highest
    # number among the live (not voided) matches that share it. Two
    # submissions that both skipped the lock compute the same number, so
    # the unique constraint still refuses one. db_default keeps inserts
    # from code that predates the column working, as for the next two.
    repeat = models.PositiveSmallIntegerField(
        default=0,
        db_default=0,
        editable=False,
        help_text=(
            "Which of the live matches with the same teams, date, and scores "
            "this is, from 0, set only at creation"
        ),
    )
    # The Organizer's own number for the match in its results file (#712).
    match_number = models.PositiveIntegerField(
        null=True,
        blank=True,
        editable=False,
        help_text="The organizer's number for the match, set only at creation",
    )
    another_match = models.BooleanField(
        default=False,
        db_default=False,
        editable=False,
        help_text=(
            "The reporting player said this is another match than one already "
            "reported, set only at creation"
        ),
    )
    corrects = models.OneToOneField(
        "self",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="corrected_by",
        error_messages=_MATCH_MESSAGES,
        help_text="The voided match this match corrects, set only by the workflow",
    )
    submission_batch = models.ForeignKey(
        SubmissionBatch,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="matches",
        error_messages=_BATCH_MESSAGES,
        help_text="The upload this match came in, set only by record_match()",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    objects = MatchQuerySet.as_manager()

    class Meta:
        verbose_name_plural = "matches"
        # Django's internal queries use the base manager, so it must be the
        # guarded one too.
        base_manager_name = "objects"
        permissions = (("moderate_match", "Can void matches in bulk"),)
        # The unusual submission rules count a submitter's matches since a
        # time (#206), so each count is an index range. The public rating
        # status (#140) reads the oldest confirmed match recorded since a
        # time, an index range too.
        indexes: ClassVar[list[models.Index]] = [
            models.Index(fields=["submitted_by_user", "created_at"]),
            models.Index(fields=["submitted_by_application", "created_at"]),
            models.Index(
                fields=["status", "created_at"], name="matches_status_created_idx"
            ),
        ]
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.CheckConstraint(
                condition=(
                    Q(submitted_by_user__isnull=False)
                    & Q(submitted_by_application__isnull=True)
                )
                | (
                    Q(submitted_by_user__isnull=True)
                    & Q(submitted_by_application__isnull=False)
                ),
                name="matches_match_one_submitter",
            ),
            models.CheckConstraint(
                condition=Q(format__in=MatchFormat.values),
                name="matches_match_format_valid",
            ),
            models.CheckConstraint(
                condition=Q(
                    format=MatchFormat.SINGLES, rating_format=RatingFormat.SINGLES
                )
                | Q(
                    format=MatchFormat.DOUBLES,
                    rating_format__in=sorted(
                        RATING_FORMATS_BY_FORMAT[MatchFormat.DOUBLES]
                    ),
                ),
                name="matches_match_rating_format_fits_format",
                violation_error_message=_RATING_FORMAT_FITS,
            ),
            models.CheckConstraint(
                condition=Q(event__isnull=False, match_type__in=EVENT_MATCH_TYPES)
                | Q(
                    event__isnull=True,
                    club__isnull=False,
                    match_type=MatchType.REC_VERIFIED,
                )
                | Q(
                    event__isnull=True,
                    club__isnull=True,
                    match_type=MatchType.SELF_REPORTED,
                )
                # A direct match: the app's label, any Club (ADR 0128).
                | Q(
                    event__isnull=True,
                    submitted_by_application__isnull=False,
                    match_type__in=DIRECT_MATCH_TYPES,
                ),
                name="matches_match_match_type_fits_source",
                violation_error_message=_MATCH_TYPE_FITS,
            ),
            models.CheckConstraint(
                condition=Q(status__in=MatchStatus.values),
                name="matches_match_status_valid",
            ),
            # Only a match with an Event has an Organizer, so a trial.
            models.CheckConstraint(
                condition=Q(organizer_trial=False) | Q(event__isnull=False),
                name="matches_match_organizer_trial_needs_event",
            ),
            # Only a direct match has an application's trial (#557).
            models.CheckConstraint(
                condition=Q(application_trial=False)
                | Q(event__isnull=True, submitted_by_application__isnull=False),
                name="matches_match_application_trial_is_direct",
            ),
            models.CheckConstraint(
                condition=Q(scoring_type__in=ScoringType.values),
                name="matches_match_scoring_type_valid",
            ),
            models.CheckConstraint(
                condition=Q(best_of__in=BestOf.values),
                name="matches_match_best_of_valid",
            ),
            models.CheckConstraint(
                condition=Q(game_target__in=GameTarget.values),
                name="matches_match_game_target_valid",
            ),
            models.CheckConstraint(
                condition=Q(win_by__in=WinBy.values),
                name="matches_match_win_by_valid",
            ),
            models.CheckConstraint(
                condition=Q(score_cap__isnull=True)
                | Q(score_cap__gt=models.F("game_target")),
                name="matches_match_score_cap_above_target",
                violation_error_message=_SCORE_CAP_ABOVE_TARGET,
            ),
            models.CheckConstraint(
                condition=Q(played_at__isnull=True, played_at_utc_offset__isnull=True)
                | Q(played_at__isnull=False, played_at_utc_offset__isnull=False),
                name="matches_match_played_at_pair",
            ),
            models.CheckConstraint(
                condition=Q(
                    played_at_utc_offset__gte=MIN_UTC_OFFSET_MINUTES,
                    played_at_utc_offset__lte=MAX_UTC_OFFSET_MINUTES,
                ),
                name="matches_match_played_at_utc_offset_range",
            ),
            models.CheckConstraint(
                condition=Q(played_on=_LOCAL_PLAYED_ON),
                name="matches_match_played_at_local_date",
            ),
            models.CheckConstraint(
                condition=Q(external_id="") | Q(submitted_by_application__isnull=False),
                name="matches_match_external_id_needs_application",
            ),
            models.CheckConstraint(
                # Raw writes skip the model's stripping.
                condition=~Q(
                    external_id__regex=f"^{_WHITESPACE_CLASS}|{_WHITESPACE_CLASS}$"
                ),
                name="matches_match_external_id_trimmed",
            ),
            # A corrected match keeps its application's external id, so only
            # matches that are not voided must differ. record_match() still
            # refuses an external id used by a match in any status.
            models.UniqueConstraint(
                fields=("submitted_by_application", "external_id"),
                condition=~Q(external_id="") & ~Q(status=MatchStatus.VOIDED),
                name="matches_match_external_id_unique_per_application",
                violation_error_message=_EXTERNAL_ID_TAKEN,
            ),
            # Only an Organizer's results file numbers its matches (#712).
            models.CheckConstraint(
                condition=Q(match_number__isnull=True)
                | Q(event__isnull=False, submitted_by_user__isnull=False),
                name="matches_match_match_number_needs_organizer",
            ),
            models.CheckConstraint(
                condition=Q(match_number__isnull=True)
                | Q(match_number__gte=1, match_number__lte=MAX_MATCH_NUMBER),
                name="matches_match_match_number_range",
            ),
            # Only a player says their report is another match (#712).
            models.CheckConstraint(
                condition=Q(another_match=False)
                | Q(event__isnull=True, submitted_by_user__isnull=False),
                name="matches_match_another_match_needs_player",
            ),
            models.UniqueConstraint(
                fields=("fingerprint", "repeat"),
                condition=~Q(fingerprint="") & ~Q(status=MatchStatus.VOIDED),
                name="matches_match_fingerprint_repeat_unique_unless_voided",
                violation_error_message="This match was already submitted.",
            ),
        ]

    def __str__(self) -> str:
        # The OPEN Code, never a name, for one rule with Club and Event.
        return self.public_code

    def save(self, *args: Any, **kwargs: Any) -> None:
        """Insert a new Match, or save only the status of an existing one.

        An existing Match may be saved only with ``update_fields`` naming
        ``status`` alone, which the workflow services in
        ``apps.matches.workflow`` do under a row lock. Any other save of an
        existing Match raises ``MatchImmutable``. Raw writes (``loaddata``,
        raw SQL) skip this.
        """
        if not self._state.adding:
            update_fields = kwargs.get("update_fields")
            if update_fields is None or set(update_fields) != {"status"}:
                raise MatchImmutable
        super().save(*args, **kwargs)

    def delete(self, *args: Any, **kwargs: Any) -> NoReturn:
        raise MatchImmutable

    @property
    def is_player_report(self) -> bool:
        """``player_report_q`` for one match, from its own fields."""
        return (
            self.event_id is None
            and self.club_id is None
            and self.match_type == MatchType.SELF_REPORTED
            and self.submitted_by_user_id is not None
        )

    def is_counted(self) -> bool:
        """True when this match counts, read from the database.

        See ``MatchQuerySet.counted``. An unsaved match never counts.
        """
        if self.pk is None:
            return False
        return Match.objects.counted().filter(pk=self.pk).exists()

    def is_told_again(self) -> bool:
        """``told_again_q`` for one match, read from the database: a player
        report beside a trusted match with the same scores."""
        return Match.objects.filter(told_again_q(), pk=self.pk).exists()

    def _match_type_fits(self) -> bool:
        """True when the match type fits the Event, Club, and submitter
        links, as the check constraint ``matches_match_match_type_fits_source``
        does: a direct match (no Event, an application submitter) may also
        store one of ``DIRECT_MATCH_TYPES``, with or without a Club (ADR
        0128)."""
        if (
            self.event_id is None
            and self.submitted_by_application_id is not None
            and self.match_type in DIRECT_MATCH_TYPES
        ):
            return True
        expected = source_match_type(
            has_event=self.event_id is not None, has_club=self.club_id is not None
        )
        if expected is None:
            return self.match_type in EVENT_MATCH_TYPES
        return self.match_type == expected

    def clean(self) -> None:
        # Django runs clean() even when a field failed, so a value may still
        # be the raw input here: check its type before using it.
        errors: dict[str, str] = {}
        has_user = self.submitted_by_user_id is not None
        has_application = self.submitted_by_application_id is not None
        if has_user == has_application:
            errors["submitted_by_user"] = _ONE_SUBMITTER
            errors["submitted_by_application"] = _ONE_SUBMITTER
        if self.external_id and not has_application:
            errors["external_id"] = _EXTERNAL_ID_NEEDS_APPLICATION
        if self.match_number is not None:
            if self.event_id is None or not has_user:
                errors["match_number"] = _MATCH_NUMBER_NEEDS_ORGANIZER
            elif not 1 <= self.match_number <= MAX_MATCH_NUMBER:
                errors["match_number"] = _MATCH_NUMBER_RANGE
        allowed = (
            RATING_FORMATS_BY_FORMAT.get(self.format)
            if isinstance(self.format, str)
            else None
        )
        if (
            allowed is not None
            and isinstance(self.rating_format, str)
            and self.rating_format in RatingFormat.values
            and self.rating_format not in allowed
        ):
            errors["rating_format"] = _RATING_FORMAT_FITS
        if isinstance(self.match_type, str) and not self._match_type_fits():
            errors["match_type"] = _MATCH_TYPE_FITS

        played_at, offset = self.played_at, self.played_at_utc_offset
        if played_at is not None and offset is None:
            errors["played_at_utc_offset"] = _PLAYED_AT_NEEDS_OFFSET
        elif played_at is None and offset is not None:
            errors["played_at"] = _OFFSET_NEEDS_PLAYED_AT
        elif isinstance(played_at, datetime.datetime) and played_at.utcoffset() is None:
            errors["played_at"] = _PLAYED_AT_NAIVE
        elif (
            isinstance(played_at, datetime.datetime)
            and isinstance(offset, int)
            and MIN_UTC_OFFSET_MINUTES <= offset <= MAX_UTC_OFFSET_MINUTES
            and isinstance(self.played_on, datetime.date)
            and not isinstance(self.played_on, datetime.datetime)
        ):
            try:
                local = played_at.astimezone(UTC) + timedelta(minutes=offset)
            except OverflowError:
                errors["played_at"] = _PLAYED_AT_OUT_OF_RANGE
            else:
                if local.date() != self.played_on:
                    errors["played_on"] = _LOCAL_DATE
        if errors:
            raise ValidationError(errors)


class MatchParticipant(_LinkMessagesModel, _InsertOnlyModel):
    """A Player on one team of a Match. A Player plays once per Match.

    Inserted once with its Match and never saved again or deleted.
    """

    match = models.ForeignKey(
        Match,
        on_delete=models.PROTECT,
        related_name="participants",
        error_messages=_MATCH_MESSAGES,
    )
    player = models.ForeignKey(
        "players.Player",
        on_delete=models.PROTECT,
        related_name="match_participations",
        error_messages=_PLAYER_MESSAGES,
    )
    team = models.CharField(max_length=1, choices=Team, error_messages=CHOICE_MESSAGES)

    objects = MatchParticipantQuerySet.as_manager()

    class Meta:
        base_manager_name = "objects"
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.CheckConstraint(
                condition=Q(team__in=Team.values),
                name="matches_matchparticipant_team_valid",
            ),
            models.UniqueConstraint(
                fields=("match", "player"),
                name="matches_matchparticipant_player_once_per_match",
                violation_error_message="This player is already in this match.",
            ),
        ]

    def __str__(self) -> str:
        # The match code and team, never the Player's name.
        return f"{self.match.public_code} team {self.team}"


class Game(_LinkMessagesModel, _InsertOnlyModel):
    """One game of a Match, numbered from 1. Scores are never negative.

    Inserted once with its Match and never saved again or deleted.
    """

    match = models.ForeignKey(
        Match,
        on_delete=models.PROTECT,
        related_name="games",
        error_messages=_MATCH_MESSAGES,
    )
    game_number = models.PositiveSmallIntegerField(error_messages=_NUMBER_MESSAGES)
    team_a_score = models.PositiveSmallIntegerField(error_messages=_NUMBER_MESSAGES)
    team_b_score = models.PositiveSmallIntegerField(error_messages=_NUMBER_MESSAGES)

    objects = GameQuerySet.as_manager()

    class Meta:
        ordering = ("match", "game_number")
        base_manager_name = "objects"
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.CheckConstraint(
                condition=Q(game_number__gte=1, game_number__lte=MAX_GAMES),
                name="matches_game_number_range",
            ),
            models.UniqueConstraint(
                fields=("match", "game_number"),
                name="matches_game_number_once_per_match",
                violation_error_message="This match already has a game with this number.",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.match.public_code} game {self.game_number}"


class ConfirmationDecision(models.TextChoices):
    """What a participant said about a Match."""

    CONFIRM = "confirm", "Confirm"
    DISPUTE = "dispute", "Dispute"
    WITHDRAW = "withdraw", "Withdraw dispute"


class MatchConfirmation(_LinkMessagesModel, _InsertOnlyModel):
    """One participant's confirmation, dispute, or withdrawal of a Match (#26).

    See CONTEXT.md, Confirmation. A Player confirms a Match at most once,
    disputes it at most once, and withdraws that dispute at most once
    (#267). A withdrawal is its own row: the dispute row stays. Only the workflow services in
    ``apps.matches.workflow`` write these rows. Like the other ledger rows,
    a row is inserted once and never changed or deleted.
    """

    match = models.ForeignKey(
        Match,
        on_delete=models.PROTECT,
        related_name="confirmations",
        error_messages=_MATCH_MESSAGES,
    )
    player = models.ForeignKey(
        "players.Player",
        on_delete=models.PROTECT,
        related_name="match_confirmations",
        error_messages=_PLAYER_MESSAGES,
    )
    decision = models.CharField(
        max_length=10, choices=ConfirmationDecision, error_messages=CHOICE_MESSAGES
    )
    created_at = models.DateTimeField(auto_now_add=True)

    objects = MatchConfirmationQuerySet.as_manager()

    class Meta:
        base_manager_name = "objects"
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.CheckConstraint(
                condition=Q(decision__in=ConfirmationDecision.values),
                name="matches_matchconfirmation_decision_valid",
            ),
            models.UniqueConstraint(
                fields=("match", "player", "decision"),
                name="matches_matchconfirmation_once_per_decision",
                violation_error_message="This player already gave this decision.",
            ),
        ]

    def __str__(self) -> str:
        # The match code and decision, never the Player's name.
        return f"{self.match.public_code} {self.decision}"


class FlagReason(models.TextChoices):
    """Why a Match was flagged for review."""

    POSSIBLE_DUPLICATE = "possible_duplicate", "Possible duplicate"
    UNUSUAL_SUBMISSION = "unusual_submission", "Unusual submission"


class FlagRule(models.TextChoices):
    """Which unusual submission rule flagged a Match (#206, ADR 0049).

    Only an ``unusual_submission`` flag has a rule, and a Match carries at
    most one flag per rule. ``player_daily_matches`` is the per-player
    daily rule (#207, ADR 0052). ``same_scores`` is a second match with the
    same teams, date, and scores from the same submitter (#712, ADR 0148).
    """

    FIRST_MATCHES = "first_matches", "First matches"
    LARGE_BATCH = "large_batch", "Large batch"
    DAILY_VOLUME = "daily_volume", "Daily volume"
    PLAYER_DAILY_MATCHES = "player_daily_matches", "Player daily matches"
    SAME_SCORES = "same_scores", "Same scores"


# Flag reasons that are signals only: they never hold a Match from
# counting, so they stay out of ``counted()`` (ADR 0029). They hold
# nothing, change no rating, and send no signal or notice. The Organizer
# admin's moderator review counts flags with these reasons (#271), and
# the match admin shows none of them (ADR 0049, ADR 0052).
SIGNAL_FLAG_REASONS: frozenset[str] = frozenset({FlagReason.UNUSUAL_SUBMISSION.value})


class FlagResolution(models.TextChoices):
    """How a flag was closed: by vouches (#270).

    ``approved``: the flagged result stands, and the flag stops holding its
    matches. Moderators resolve no flag (#273), so vouching, which always
    approves, is the only way a flag is closed now.

    ``dismissed`` is a legacy stored value: a moderator's flag resolution
    wrote it before #273, and nothing writes it any more. It is kept so
    those rows stay valid under the field's choices and its check
    constraint, as the club-only ``rec_verified`` match type is kept for
    legacy matches. A dismissed flag holds nothing, like an approved one.
    """

    APPROVED = "approved", "Approved"
    DISMISSED = "dismissed", "Dismissed"


class MatchFlag(_LinkMessagesModel):
    """A flag on a Match: a hold, or a signal only (#40, #206).

    An open ``possible_duplicate`` flag holds its matches from counting
    until it is resolved. An ``unusual_submission`` flag is a signal only
    and holds nothing.

    See CONTEXT.md, Flagged Match. ``record_match()`` creates a
    ``possible_duplicate`` flag for each earlier Match that may be the same
    match (``apps.matches.repeats``): not voided, with the same teams and
    date, and mostly with other scores. ``duplicate_of`` is set to it. A flag
    is a row of its own, so reviewing one never edits the Match in the ledger.

    An open ``possible_duplicate`` flag holds both its ``match`` and its
    ``duplicate_of`` from counting until it is resolved, whatever
    the new Match's status or submitter (ADR 0011), with two refinements
    (``holding_flag_q``): a voided match, expired or corrected, no longer
    holds the other one, and a player's report holds a trusted match only
    once it is confirmed with other scores (ADR 0148). A flag between a
    report and a trusted match with the same scores (``twins``) links one
    match told twice: the trusted one counts, the report never does, and
    nobody can vouch on it. The engine adapter counts only ``counted()``
    matches (``counted_engine_matches``).

    The hold period (ADR 0034): a flag still open after
    ``MATCH_DUPLICATE_HOLD_DAYS`` whose earlier match is confirmed makes
    the daily ``expire_disputes_and_holds`` void its newer match. The
    earlier one is ``duplicate_of``, except that a correction keeps its
    original's place while its chain keeps the same teams and date: each
    side ranks by the first match of its own same-teams-and-date chain
    (through ``corrects``), and the one recorded first is the earlier one.
    A trusted match told again by a confirmed report takes that report's
    place (ADR 0148). That ends the hold on the earlier one, which counts
    again unless another open flag still holds it. A hold against a pending or disputed
    earlier match never ends this way. The flag itself stays open.

    The parties end a hold by vouching (ADR 0034,
    ``apps.matches.workflow.vouch_for_match``): each match of the flag is
    vouched for at its own level, an Event match by its Event's verified
    Organizer and a self-reported match by one player of each team. Each
    vouch is a ``MatchVouch`` row. Once both matches are vouched for, the
    flag is resolved as approved.

    A flag is resolved only by vouching, which sets ``resolution`` and
    ``resolved_at`` together (a check constraint). Both are empty while
    the flag is open. A flag row is never deleted. The resolver and reason
    are in its Audit Event, not on the flag.

    An ``unusual_submission`` flag (#206, ADR 0049) is a signal only
    (``SIGNAL_FLAG_REASONS``): ``record_match()`` writes one per
    ``FlagRule`` that fires for a match with an Event, and it holds
    nothing, so the match counts at once. It names its ``rule`` and no
    other match, and stays open: nothing resolves it. A
    ``possible_duplicate`` flag has no rule.
    """

    match = models.ForeignKey(
        Match,
        on_delete=models.PROTECT,
        related_name="flags",
        error_messages=_MATCH_MESSAGES,
    )
    reason = models.CharField(
        max_length=30, choices=FlagReason, error_messages=CHOICE_MESSAGES
    )
    duplicate_of = models.ForeignKey(
        Match,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="duplicate_flags",
        error_messages=_MATCH_MESSAGES,
    )
    created_at = models.DateTimeField(auto_now_add=True)
    resolution = models.CharField(
        max_length=20,
        choices=FlagResolution,
        blank=True,
        error_messages=CHOICE_MESSAGES,
    )
    resolved_at = models.DateTimeField(null=True, blank=True)
    rule = models.CharField(
        max_length=30,
        choices=FlagRule,
        blank=True,
        default="",
        error_messages=CHOICE_MESSAGES,
    )

    class Meta:
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.CheckConstraint(
                condition=Q(reason__in=FlagReason.values),
                name="matches_matchflag_reason_valid",
            ),
            models.CheckConstraint(
                condition=Q(rule="") | Q(rule__in=FlagRule.values),
                name="matches_matchflag_rule_valid",
            ),
            models.CheckConstraint(
                condition=Q(reason=FlagReason.POSSIBLE_DUPLICATE, rule="")
                | Q(reason=FlagReason.UNUSUAL_SUBMISSION, rule__in=FlagRule.values),
                name="matches_matchflag_rule_matches_reason",
                violation_error_message=(
                    "An unusual submission flag names its rule, and no other "
                    "flag has one."
                ),
            ),
            models.UniqueConstraint(
                fields=("match", "rule"),
                condition=~Q(rule=""),
                name="matches_matchflag_once_per_rule",
                violation_error_message=(
                    "This match already has a flag for that rule."
                ),
            ),
            models.CheckConstraint(
                condition=Q(resolution="", resolved_at__isnull=True)
                | (
                    Q(resolution__in=FlagResolution.values)
                    & Q(resolved_at__isnull=False)
                ),
                name="matches_matchflag_resolution_set_together",
                violation_error_message=(
                    "A resolved flag has both a resolution and a time."
                ),
            ),
            models.CheckConstraint(
                condition=Q(
                    reason=FlagReason.POSSIBLE_DUPLICATE, duplicate_of__isnull=False
                )
                | (
                    ~Q(reason=FlagReason.POSSIBLE_DUPLICATE)
                    & Q(duplicate_of__isnull=True)
                ),
                name="matches_matchflag_duplicate_of_matches_reason",
                violation_error_message=(
                    "A possible duplicate flag names the match it may duplicate."
                ),
            ),
            models.CheckConstraint(
                condition=~Q(duplicate_of=F("match")),
                name="matches_matchflag_not_self",
                violation_error_message="A match cannot duplicate itself.",
            ),
            models.UniqueConstraint(
                fields=("match", "duplicate_of"),
                name="matches_matchflag_once_per_pair",
                violation_error_message=(
                    "This match is already flagged as a duplicate of that match."
                ),
            ),
        ]

    def __str__(self) -> str:
        # The match code and reason, never a name.
        return f"{self.match.public_code} flag {self.reason}"

    @property
    def twins(self) -> tuple[Match, Match] | None:
        """(report, trusted match) when this open flag links a player report
        and its twin, one match told twice; else None.

        ``twin_flag_q`` for one flag, from its own fields and its matches'.
        """
        one, other = self.match, self.duplicate_of
        if (
            other is None
            or self.reason != FlagReason.POSSIBLE_DUPLICATE
            or self.resolved_at is not None
            or one.is_player_report == other.is_player_report
            or not one.fingerprint
            or one.fingerprint != other.fingerprint
        ):
            return None
        report, trusted = (one, other) if one.is_player_report else (other, one)
        return None if trusted.status == MatchStatus.VOIDED else (report, trusted)

    @staticmethod
    def holds(held: Match, other: Match, *, told_again: Collection[int]) -> bool:
        """True when an open ``possible_duplicate`` flag between the two
        matches holds ``held`` because of ``other``, whichever is newer.

        ``holding_flag_q`` for one flag, from its matches' own fields.
        ``told_again`` are the row ids of the reports told again
        (``told_again_q``), which the two matches alone do not tell.
        """
        if other.status == MatchStatus.VOIDED:
            return False
        lets_off = other.pk in told_again or (
            other.is_player_report
            and not held.is_player_report
            and other.status != MatchStatus.CONFIRMED
        )
        return not lets_off


class MatchVouch(_LinkMessagesModel, _InsertOnlyModel):
    """One voucher's statement that a held match is not a duplicate (#270).

    See CONTEXT.md, Flagged Match, and ADR 0034. A vouch names an open
    ``possible_duplicate`` flag, one of its two matches, and the voucher:
    an Account (a player of a self-reported match, or a member of an Event
    match's verified Organizer) or a Partner Application (the one that
    submitted an Event match, or its own direct match, #558). Exactly one of ``account`` and
    ``application`` is set. A voucher vouches for a match on a flag at
    most once. Only ``apps.matches.workflow.vouch_for_match`` writes these
    rows, and checks that ``match`` is one of the flag's two matches. Like
    the other ledger rows, a vouch is inserted once and never changed or
    deleted (``MatchImmutable``).
    """

    flag = models.ForeignKey(
        MatchFlag,
        on_delete=models.PROTECT,
        related_name="vouches",
        error_messages=_FLAG_MESSAGES,
    )
    match = models.ForeignKey(
        Match,
        on_delete=models.PROTECT,
        related_name="vouches",
        error_messages=_MATCH_MESSAGES,
    )
    account = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="match_vouches",
        error_messages=_USER_MESSAGES,
    )
    application = models.ForeignKey(
        settings.OAUTH2_PROVIDER_APPLICATION_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="match_vouches",
        error_messages=_APPLICATION_MESSAGES,
    )
    created_at = models.DateTimeField(auto_now_add=True)

    objects = MatchVouchQuerySet.as_manager()

    class Meta:
        verbose_name_plural = "match vouches"
        base_manager_name = "objects"
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.CheckConstraint(
                condition=(Q(account__isnull=False) & Q(application__isnull=True))
                | (Q(account__isnull=True) & Q(application__isnull=False)),
                name="matches_matchvouch_one_voucher",
                violation_error_message=_ONE_VOUCHER,
            ),
            models.UniqueConstraint(
                fields=("flag", "match", "account"),
                condition=Q(account__isnull=False),
                name="matches_matchvouch_account_once",
                violation_error_message="This account already vouched for this match.",
            ),
            models.UniqueConstraint(
                fields=("flag", "match", "application"),
                condition=Q(application__isnull=False),
                name="matches_matchvouch_application_once",
                violation_error_message=(
                    "This application already vouched for this match."
                ),
            ),
        ]

    def __str__(self) -> str:
        # The match code, never the voucher: an Account's __str__ is its email.
        return f"{self.match.public_code} vouch"


class VoidDisputeOutcome(models.TextChoices):
    """How a player's dispute of an Organizer's void ended (#586)."""

    WITHDRAWN = "withdrawn", "Withdrawn"
    UPHELD = "upheld", "Upheld"
    RESTORED = "restored", "Restored"
    CORRECTED = "corrected", "Corrected"
    EXPIRED = "expired", "Expired"


class VoidDispute(_LinkMessagesModel):
    """One Player's dispute of an Organizer's void of their Match (#586).

    See CONTEXT.md, Void Dispute, and ADR 0131. The Match stays voided: a
    void dispute is tracked beside it and never changes the ledger. The
    case on a Match is open while any of its rows is open (``outcome``
    blank). A Player disputes a void at most once. Like ``MatchFlag``, the
    row is not part of the ledger and changes once, when it closes: the
    Audit Events keep the history. Only ``apps.matches.workflow`` writes
    these rows.

    It is apart from ``MatchConfirmation``, whose rows are the disputes of
    a match that was not voided: a Player who disputed the match earlier
    and withdrew may still dispute its void.
    """

    match = models.ForeignKey(
        Match,
        on_delete=models.PROTECT,
        related_name="void_disputes",
        error_messages=_MATCH_MESSAGES,
    )
    player = models.ForeignKey(
        "players.Player",
        on_delete=models.PROTECT,
        related_name="void_disputes",
        error_messages=_PLAYER_MESSAGES,
    )
    created_at = models.DateTimeField(auto_now_add=True)
    closed_at = models.DateTimeField(null=True, blank=True)
    outcome = models.CharField(
        max_length=10,
        choices=VoidDisputeOutcome,
        blank=True,
        default="",
        error_messages=CHOICE_MESSAGES,
    )

    class Meta:
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.CheckConstraint(
                condition=Q(outcome="") | Q(outcome__in=VoidDisputeOutcome.values),
                name="matches_voiddispute_outcome_valid",
            ),
            models.CheckConstraint(
                condition=Q(outcome="", closed_at__isnull=True)
                | (~Q(outcome="") & Q(closed_at__isnull=False)),
                name="matches_voiddispute_closed_with_outcome",
                violation_error_message=(
                    "A closed void dispute has both an outcome and a time."
                ),
            ),
            models.UniqueConstraint(
                fields=("match", "player"),
                name="matches_voiddispute_once_per_player",
                violation_error_message="This player already disputed this void.",
            ),
        ]
        indexes: ClassVar[list[models.Index]] = [
            # The daily expiry and the lists read only the open rows.
            models.Index(
                fields=["created_at"],
                condition=Q(outcome=""),
                name="matches_voiddispute_open_idx",
            ),
        ]

    def __str__(self) -> str:
        # The match code, never the Player's name.
        return f"{self.match.public_code} void dispute"


# A Results File's location is stored on each of its matches.
MATCH_LOCATION_MAX: int = Match._meta.get_field("location").max_length or 0


class ResultsFileStatus(models.TextChoices):
    """Where a Results File is in its processing (#71)."""

    PENDING = "pending", "Pending"
    DONE = "done", "Done"
    FAILED = "failed", "Failed"


_ERROR_CODE_NEEDS_FAILED = "Only a failed results file has an error code."


class ResultsFile(_LinkMessagesModel, _CleanedTextModel):
    """A CSV results file an organizer sent, and its report (#71, CONTEXT.md).

    Created by ``apps.matches.results_files.create_results_file`` with its
    Submission Batch (the uploader and the Event), and changed only by that
    module's processing and sweep, and by a bulk void of its batch. It is
    not a ledger row: its report grows as each row is processed, and its
    status and content change once, when processing ends.

    ``content`` holds the raw file, which has player names and IDs, only
    until processing ends (done or failed); then it is emptied. ``report``
    holds one result per match row: row number, sequence, result, the
    Match's OPEN Code, and issues and warnings as columns, code, and fixed
    message. It never holds a name or a submitted cell value.
    ``error_code`` is set only for a file that failed as a whole.
    """

    public_code_type = CodeType.RESULTS_FILE
    TEXT_FIELDS: ClassVar[tuple[str, ...]] = ("location",)

    submission_batch = models.OneToOneField(
        SubmissionBatch,
        on_delete=models.PROTECT,
        related_name="results_file",
        error_messages=_BATCH_MESSAGES,
    )
    game_target = models.PositiveSmallIntegerField(
        choices=GameTarget,
        default=GameTarget.ELEVEN,
        error_messages=_INTEGER_CHOICE_MESSAGES,
    )
    win_by = models.PositiveSmallIntegerField(
        choices=WinBy,
        default=WinBy.TWO,
        db_default=WinBy.TWO,
        error_messages=_INTEGER_CHOICE_MESSAGES,
    )
    score_cap = models.PositiveSmallIntegerField(
        null=True, blank=True, error_messages=_NUMBER_MESSAGES
    )
    location = models.CharField(
        max_length=MATCH_LOCATION_MAX,
        blank=True,
        default="",
        help_text="The place's name, such as a court or park. Never a street address.",
    )
    status = models.CharField(
        max_length=10,
        choices=ResultsFileStatus,
        default=ResultsFileStatus.PENDING,
        error_messages=CHOICE_MESSAGES,
    )
    error_code = models.CharField(max_length=32, blank=True, default="")
    content = models.BinaryField(blank=True, default=b"", editable=False)
    report = models.JSONField(default=list, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    # When processing was last queued: the sweep queues a file again only
    # when this is old enough (``apps.matches.results_files``).
    queued_at = models.DateTimeField(default=timezone.now, editable=False)
    processed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.CheckConstraint(
                condition=Q(status__in=ResultsFileStatus.values),
                name="matches_resultsfile_status_valid",
            ),
            models.CheckConstraint(
                condition=Q(game_target__in=GameTarget.values),
                name="matches_resultsfile_game_target_valid",
            ),
            models.CheckConstraint(
                condition=Q(win_by__in=WinBy.values),
                name="matches_resultsfile_win_by_valid",
            ),
            models.CheckConstraint(
                condition=Q(score_cap__isnull=True)
                | Q(score_cap__gt=models.F("game_target")),
                name="matches_resultsfile_score_cap_above_target",
                violation_error_message=_SCORE_CAP_ABOVE_TARGET,
            ),
            models.CheckConstraint(
                condition=Q(status=ResultsFileStatus.FAILED) | Q(error_code=""),
                name="matches_resultsfile_error_code_needs_failed",
                violation_error_message=_ERROR_CODE_NEEDS_FAILED,
            ),
        ]

    def clean(self) -> None:
        super().clean()
        # Report the cap on its own field (the check constraint would name
        # no field). A value may still be raw input: check its type.
        cap, target = self.score_cap, self.game_target
        if (
            isinstance(cap, int)
            and not isinstance(cap, bool)
            and isinstance(target, int)
            and target in GameTarget.values
            and cap <= target
        ):
            raise ValidationError({"score_cap": _SCORE_CAP_ABOVE_TARGET})

    def __str__(self) -> str:
        # The OPEN Code only, never the uploader or the file.
        return self.public_code


class BulkVoidScope(models.TextChoices):
    """What a bulk void reaches (ADR 0032): what a moderator chose, the
    trial matches of an application a moderator revoked (#559, ADR 0128),
    or one results upload its Event's Organizer voids (#761)."""

    BATCH = "batch", "Upload batch"
    SUBMITTER = "submitter", "Submitter since a date"
    REVOCATION = "revocation", "Trial matches of a revoked application"
    ORGANIZER = "organizer", "Results upload, by its organizer"


class BulkVoidRun(models.Model):
    """One bulk void, run in the background (#542, ADR 0125).

    The match admin creates the run when the moderator confirms, or the
    revocation of a Partner Application does (#559), or a member of an
    Event's Organizer voids one of its results files (#761), and the
    ``run_bulk_void`` task reads it by row id, so only the id passes
    through the broker. ``requested_by`` is that moderator or member. The
    scope is fixed when the run is created: ``submission_batch`` (a
    moderator's or an Organizer's run), or one submitter (``submitted_by_user`` or
    ``submitted_by_application``) with ``recorded_since``, or the trial
    matches of a revoked ``submitted_by_application``, and only
    matches with a row id up to ``last_match_id`` (the largest in scope
    then), so matches recorded later are left for a later run.

    ``done_through_match_id`` and the three counts are the run's progress,
    saved in the same transaction as each match's void, under the run's
    row lock, so a run that stopped partway resumes where it stopped with
    exact counts. ``progressed_at`` is when it last did a match (or was
    queued again by the sweep), so the sweep finds a run that stalled.
    ``notice_batch_ids`` holds the batches whose Results Files the run
    failed, whose recorded match notices are sent once it finishes.
    ``notice_match_ids`` holds the matches an Organizer's run voided, whose
    players get one void notice when it finishes (#761), stored with each
    void; it stays empty for every other scope.
    ``finished_at`` is set, with the run's one ``match.bulk_void`` Audit
    Event, when it finishes. The row is not part of the ledger: only the
    progress fields change. ``__str__`` names no submitter or requester.
    """

    scope = models.CharField(max_length=16, choices=BulkVoidScope.choices)
    submission_batch = models.ForeignKey(
        SubmissionBatch,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )
    submitted_by_user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )
    submitted_by_application = models.ForeignKey(
        settings.OAUTH2_PROVIDER_APPLICATION_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )
    recorded_since = models.DateField(null=True, blank=True)
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    reason = models.TextField()
    last_match_id = models.PositiveBigIntegerField(default=0)
    done_through_match_id = models.PositiveBigIntegerField(default=0)
    voided = models.PositiveIntegerField(default=0)
    skipped = models.PositiveIntegerField(default=0)
    refused = models.PositiveIntegerField(default=0)
    notice_batch_ids = models.JSONField(default=list, blank=True)
    # ``db_default`` lets the release before this one insert rows during a
    # deploy.
    notice_match_ids = models.JSONField(
        default=list, db_default=Value([], models.JSONField()), blank=True
    )
    created_at = models.DateTimeField(default=timezone.now, editable=False)
    progressed_at = models.DateTimeField(default=timezone.now)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.CheckConstraint(
                condition=(
                    Q(scope__in=(BulkVoidScope.BATCH, BulkVoidScope.ORGANIZER))
                    & Q(submission_batch__isnull=False)
                    & Q(submitted_by_user__isnull=True)
                    & Q(submitted_by_application__isnull=True)
                    & Q(recorded_since__isnull=True)
                )
                | (
                    Q(scope=BulkVoidScope.SUBMITTER)
                    & Q(submission_batch__isnull=True)
                    & Q(recorded_since__isnull=False)
                    & (
                        (
                            Q(submitted_by_user__isnull=False)
                            & Q(submitted_by_application__isnull=True)
                        )
                        | (
                            Q(submitted_by_user__isnull=True)
                            & Q(submitted_by_application__isnull=False)
                        )
                    )
                )
                | (
                    Q(scope=BulkVoidScope.REVOCATION)
                    & Q(submission_batch__isnull=True)
                    & Q(submitted_by_user__isnull=True)
                    & Q(submitted_by_application__isnull=False)
                    & Q(recorded_since__isnull=True)
                ),
                name="matches_bulkvoidrun_scope_fits_target",
                violation_error_message="A bulk void run names exactly its scope.",
            ),
        ]

    def __str__(self) -> str:
        # Never the submitter or the requester: an Account's __str__ is its
        # email.
        return f"Bulk void run {self.pk}"


class NoticeKind(models.TextChoices):
    """What a match notice is about. The values are the notification kinds
    of ``apps.notifications.models.NotificationKind`` for match notices."""

    MATCH_CONFIRMATION_REQUESTED = (
        "match_confirmation_requested",
        "Match confirmation requested",
    )
    MATCH_DISPUTED = "match_disputed", "Match disputed"
    MATCH_HELD = "match_held", "Match held"
    MATCH_RECORDED = "match_recorded", "Match recorded"
    MATCH_VOIDED = "match_voided", "Match voided"
    MATCH_VOID_DISPUTED = "match_void_disputed", "Match void disputed"


class NoticeDigestEntry(models.Model):
    """One match notice waiting for its Account's digest email (#37, ADR 0127).

    The notice callbacks store one row per Account, kind, and match in
    place of an email; the hourly digest task sends each Account one email
    listing what is still true, then deletes the rows in the transaction
    that queues it. A working row, not part of the ledger: it is deleted
    once sent, dropped when stale, and deleted with its Account. It holds
    no text: the email is built from the match at send time.
    """

    account = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="+",
    )
    kind = models.CharField(max_length=40, choices=NoticeKind.choices)
    match = models.ForeignKey(Match, on_delete=models.PROTECT, related_name="+")
    # The recipient's team in the match, A or B, or blank for a member of
    # the Event's Organizer, who sees team A first.
    team = models.CharField(max_length=1, choices=Team.choices, blank=True)
    # The day a hold ends on its own; only for a hold. A dispute's end is
    # worked out again at send time.
    ends_on = models.DateField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)
    # Raised each time the notice is stored again on this row. The digest
    # deletes a row only when its revision is still the one it read, so a
    # notice stored during a run waits for the next one.
    revision = models.PositiveIntegerField(default=0)

    class Meta:
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["account", "kind", "match"],
                name="matches_noticedigestentry_one_per_notice",
            ),
        ]

    def __str__(self) -> str:
        # Never the Account: an Account's __str__ is its email.
        return f"Notice digest entry {self.pk}"
