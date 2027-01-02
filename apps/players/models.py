"""Players and their privacy settings. See ADR 0002 and ADR 0009.

Create a Player through ``apps.players.services.create_player``, which
also creates its PlayerPrivacy row. When the birth year or month is set
or changed, the player must be 13 or older (``apps.players.age``, issue
#114). Only the player changes these fields and settings, through the
services in that module.
"""

import unicodedata
from collections.abc import Collection
from typing import TYPE_CHECKING, Any, ClassVar

from django.conf import settings
from django.contrib.auth.models import AnonymousUser
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import Q
from django.utils import timezone

from apps.clubs.models import _LinkMessagesModel
from apps.encryption.fields import (
    EncryptedCharField,
    EncryptedPositiveSmallIntegerField,
)
from apps.players.age import is_old_enough
from apps.players.estimate import (
    DECIMALS_MESSAGE,
    ESTIMATED_RATING_MAX,
    ESTIMATED_RATING_MIN,
    NUMBER_MESSAGE,
)
from apps.public_ids.codes import CodeType
from apps.public_ids.models import PublicCodeModel

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

# The under-13 refusal: fixed, with no age in it (issue #114). The Player
# create endpoint matches it to refuse the session (issue #220).
UNDER_MINIMUM_AGE_MESSAGE = "This birth year and month can't be used."
# A future birth year and month. The Player create endpoint refuses the
# session for it too, as signup does (issue #225).
FUTURE_BIRTH_MONTH_MESSAGE = "The birth year and month cannot be in the future."
# Set once, when the Player is created, and never changed by the player
# after that (issue #225). The display name is built from the first and
# last name given at signup (issue #354, ADR 0062): the player chooses only
# how the last name is shown (``name_format``). Fixed messages, never the
# submitted value.
SET_ONCE_MESSAGES = {
    "display_name": "Your display name can't be changed.",
    "birth_year": "Your birth year and month can't be changed.",
    "birth_month": "Your birth year and month can't be changed.",
    "gender_division": "Your gender can't be changed.",
}
SET_ONCE_FIELDS: tuple[str, ...] = tuple(SET_ONCE_MESSAGES)
SET_ONCE_CODE = "set_once"
# Messages never include the submitted value (CLAUDE.md, API). Django's
# defaults for these keys do.
_CHOICE_MESSAGES = {"invalid_choice": "Choose one of the listed options."}
_GENDER_DIVISION_REQUIRED = "Choose a gender."
_GENDER_DIVISION_MESSAGES = {
    **_CHOICE_MESSAGES,
    "blank": _GENDER_DIVISION_REQUIRED,
    "null": _GENDER_DIVISION_REQUIRED,
}
_WHOLE_NUMBER = "Enter a whole number."
_ON_OR_OFF = "Choose on or off."
_INTEGER_MESSAGES = {"invalid": _WHOLE_NUMBER}
_BIRTH_REQUIRED = "This field is required."
# The player's own estimated rating (issue #862), as
# ``apps.players.estimate`` words them. An in-range value has too many
# digits only when it has too many decimals.
_ESTIMATED_RATING_MESSAGES = {
    "invalid": NUMBER_MESSAGE,
    "min_value": NUMBER_MESSAGE,
    "max_value": NUMBER_MESSAGE,
    "max_whole_digits": NUMBER_MESSAGE,
    "max_digits": DECIMALS_MESSAGE,
    "max_decimal_places": DECIMALS_MESSAGE,
}
_ESTIMATED_RATING_VALIDATORS = (
    MinValueValidator(ESTIMATED_RATING_MIN),
    MaxValueValidator(ESTIMATED_RATING_MAX),
)
_ESTIMATED_RATING_IN_RANGE = Q(
    estimated_rating__gte=ESTIMATED_RATING_MIN,
    estimated_rating__lte=ESTIMATED_RATING_MAX,
)
CONTROL_CHARACTER_MESSAGE = "Remove control or invalid characters."
# Control characters (Postgres cannot store NUL) and lone surrogates
# (not encodable as UTF-8).
_REFUSED_CATEGORIES = frozenset({"Cc", "Cs"})
# Letters and symbols that render blank.
_FILLERS = frozenset({"\u115f", "\u1160", "\u3164", "\uffa0", "\u2800", "\U0001d159"})
# Letters, numbers, punctuation, and symbols, plus characters unassigned
# in Python's Unicode data (Cn): newer scripts and emoji land there until
# Python catches up.
_VISIBLE_CATEGORY_GROUPS = ("L", "N", "P", "S", "Cn")

# Text fields stripped and checked for control characters before field
# validation, so max_length counts the stored value.
TEXT_FIELDS = (
    "display_name",
    "first_name",
    "last_name",
    "city",
    "region",
)
# The first and last name given at signup (issue #354, ADR 0062). Required
# for every new Player; NULL only for a Player stored before them whose
# old legal name did not split, or after a removal (#190, #116).
NAME_FIELDS = ("first_name", "last_name")
# Optional text fields where None means cleared, stored as "".
OPTIONAL_TEXT_FIELDS = ("city", "region")
# Fields that take only text (or None). Django's own conversion calls
# str(), which turns any value into text and raises ValueError on an int
# past Python's digit limit.
STRING_FIELDS = (*TEXT_FIELDS, "gender_division")
_NOT_TEXT = "Enter text."
BIRTH_FIELDS = ("birth_year", "birth_month")

EARLIEST_BIRTH_YEAR = 1900
DISPLAY_NAME_MAX_LENGTH = 64
_FIRST_NAME_REQUIRED = "Enter your first name."
_LAST_NAME_REQUIRED = "Enter your last name."
_FIRST_NAME_MESSAGES = {"blank": _FIRST_NAME_REQUIRED, "null": _FIRST_NAME_REQUIRED}
_LAST_NAME_MESSAGES = {"blank": _LAST_NAME_REQUIRED, "null": _LAST_NAME_REQUIRED}
NAME_REQUIRED_MESSAGES = {
    "first_name": _FIRST_NAME_REQUIRED,
    "last_name": _LAST_NAME_REQUIRED,
}
# Fields save() checks, since the database cannot (ADR 0046): their
# columns are text, with no length limit or check constraint.
ENCRYPTED_TEXT_FIELDS = ("first_name", "last_name", "gender_division")
ENCRYPTED_CHECKED_FIELDS = (*BIRTH_FIELDS, *ENCRYPTED_TEXT_FIELDS)

# One setting per profile detail other than the display name, which has
# none (ADR 0002). Confirmed match history, rating history, and current
# Ratings have none either: every signed-in Account sees them (ADR 0097).
# ``gender_division_visibility`` and ``age_group_visibility`` cover the
# gender division, and the age and age group, on the profile (#404, #563).
# They also decide who the community ratings by division and by age count
# (#733, ADR 0153), and private ends the player's own group standing by that
# detail at once (#738, ADR 0168).
# ``search_visibility`` decides whether the player appears in player
# search at all (#323): it hides no detail, but is a visibility level like
# the rest. The two ranking settings (#322, ADR 0077, ADR 0103) decide
# which rankings the player appears in: ``ranking_visibility`` is the main
# switch for every ranking, and ``area_ranking_visibility`` covers rankings
# with an area filter. ``ranking_visibility`` also decides whether the
# player has a rating percentile and whether their rating counts in other
# players' percentiles (#57, ADR 0109), and whether the player counts in any
# community chart about players (#723, #733, ADR 0153). Private also ends the
# player's own group standings at once (#738, ADR 0168). Each later setting is
# added at the end, so the earlier order is kept.
PRIVACY_SETTINGS = (
    "city_region_visibility",
    "stats_visibility",
    "club_visibility",
    "gender_division_visibility",
    "age_group_visibility",
    "search_visibility",
    "ranking_visibility",
    "area_ranking_visibility",
    "picture_visibility",
)
# Every field ``update_privacy()`` changes: the visibility settings, and how
# the last name is shown in the display name (issue #354, ADR 0062).
PRIVACY_FIELDS = (*PRIVACY_SETTINGS, "name_format")
# Settings ADR 0097 retired. They are not in ``PRIVACY_SETTINGS`` or
# ``PRIVACY_FIELDS``, so the API never offers them and ``update_privacy()``
# refuses them as unknown. ``match_history_visibility`` is read by nothing.
# Since ADR 0123 nothing reads ``rating_visibility`` or
# ``rating_history_visibility`` either, partner sharing included.
# ``create_player()`` still writes all three as before, so the previous
# release behaves the same during a deploy. A follow-up migration drops
# ``match_history_visibility``; a later change may drop the other two.
# ``division_ranking_visibility`` joined them with ADR 0103: rankings exist
# only for singles and doubles, so no men's or women's doubles ranking is
# left for it to control. It is read by nothing, and ``create_player()``
# and Account deletion still write it, for code running during the deploy.
# A later release drops its column.
DEPRECATED_PRIVACY_SETTINGS = (
    "match_history_visibility",
    "rating_history_visibility",
    "rating_visibility",
    "division_ranking_visibility",
)


class Visibility(models.TextChoices):
    """Who may see a profile detail. ``PRIVATE`` is the most restrictive."""

    SIGNED_IN = "signed_in", "Signed-in players"
    PRIVATE = "private", "Only me"


class GenderDivision(models.TextChoices):
    """The gender division a Player enters (issue #215).

    Every new Player has one. The column still allows an empty value,
    only so that a removal (the under-13 removal, #190, ADR 0059, or
    Account deletion, #116) can clear it.
    """

    MENS = "mens", "Men's"
    WOMENS = "womens", "Women's"


class NameFormat(models.TextChoices):
    """How the display name shows the last name (issue #354, ADR 0062).

    ``FIRST_LAST_INITIAL`` is the more private one: the first name and the
    last name's initial.
    """

    FULL = "full", "First and last name"
    FIRST_LAST_INITIAL = "first_last_initial", "First name and last initial"


# The values save() accepts: a division, or "" for a later removal.
_STORED_DIVISIONS = frozenset({"", *GenderDivision.values})


class Player(_LinkMessagesModel, PublicCodeModel):
    """A person who plays matches and has ratings (CONTEXT.md, Player).

    Every Player belongs to one Account, and an Account has at most one
    Player (ADR 0002). The fields are the ones ADR 0009 allows, and no
    others: never a full birthdate or a raw gender.
    """

    public_code_type = CodeType.PLAYER

    # PROTECT: deleting an Account keeps a Player that is in the Ledger,
    # with its personal data cleared, linked to the kept, cleared Account
    # (ADR 0002, ADR 0048).
    account = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="player",
        error_messages={"invalid": "Choose an existing account."},
    )
    display_name = models.CharField(max_length=DISPLAY_NAME_MAX_LENGTH)
    # The first and last name, birth year and month, and gender division
    # are stored encrypted (ADR 0046). The database cannot check them, so
    # save() applies their rules (_check_encrypted_fields).
    # The first and last name given at signup (issue #354, ADR 0062), set
    # once, when the Player is created: the display name is built from them
    # and ``PlayerPrivacy.name_format``. NULL only for a Player stored before
    # them whose old legal name did not split at a space, or after a removal
    # (#190, #116): the column then needs no key to add.
    first_name = EncryptedCharField(
        max_length=DISPLAY_NAME_MAX_LENGTH,
        null=True,
        error_messages=_FIRST_NAME_MESSAGES,
    )
    last_name = EncryptedCharField(
        max_length=DISPLAY_NAME_MAX_LENGTH,
        null=True,
        error_messages=_LAST_NAME_MESSAGES,
    )
    # Required for every new Player (blank=False, so full_clean refuses
    # None). NULL only after Account deletion (#116) or a moderator's
    # under-13 removal (#190, ADR 0059) removes them.
    birth_year = EncryptedPositiveSmallIntegerField(
        null=True,
        validators=[MinValueValidator(EARLIEST_BIRTH_YEAR)],
        error_messages=_INTEGER_MESSAGES,
    )
    # Never the day (ADR 0009).
    birth_month = EncryptedPositiveSmallIntegerField(
        null=True,
        validators=[MinValueValidator(1), MaxValueValidator(12)],
        error_messages=_INTEGER_MESSAGES,
    )
    # Required for every new Player (issue #215). save() still allows "",
    # for a removal (#190, ADR 0059, or Account deletion, #116).
    gender_division = EncryptedCharField(
        max_length=8,
        choices=GenderDivision,
        error_messages=_GENDER_DIVISION_MESSAGES,
    )
    city = models.CharField(max_length=100, blank=True)
    region = models.CharField(max_length=100, blank=True)
    # The Club the player says they play at (issue #157). Only the player
    # sets or changes it (``update_profile``); others only remove it:
    # Account deletion and the under-13 removal clear it, and deleting the
    # Club sets it to NULL. ``club_visibility`` decides who else sees it. A
    # home club is one of the player's Clubs (``ClubMembership``, #884).
    home_club = models.ForeignKey(
        "clubs.Club",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="home_players",
        error_messages={"invalid": "Choose an existing club."},
    )
    # The profile picture (#169, ADR 0107): the random token of its storage
    # key (``pictures/<token>/<size>.webp``) and a random version token for
    # its URL, both new on every upload and "" when there is none. Only
    # ``apps.players.pictures`` writes them. The key is never returned,
    # logged, or put in an Audit Event, a task argument, or an error.
    # ``db_default`` lets the release before this one insert rows during a
    # deploy.
    picture_key = models.CharField(max_length=32, blank=True, default="", db_default="")
    picture_version = models.CharField(
        max_length=32, blank=True, default="", db_default=""
    )
    # Set by a moderator's removal (ADR 0107): the player cannot upload
    # again.
    picture_upload_blocked = models.BooleanField(default=False, db_default=False)
    # The player's own choice (issue #303, ADR 0041): whether OPEN emails
    # them about a match a trusted submitter recorded. Not a privacy
    # setting: it hides nothing from anyone, and no other email or any
    # in-app notification follows it. ``db_default`` as for the picture.
    recorded_match_emails = models.BooleanField(
        default=True,
        db_default=True,
        error_messages={"invalid": _ON_OR_OFF, "null": _ON_OR_OFF},
    )
    # The same choice for the daily rating change email (issue #58, ADR
    # 0145).
    rating_change_emails = models.BooleanField(
        default=True,
        db_default=True,
        error_messages={"invalid": _ON_OR_OFF, "null": _ON_OR_OFF},
    )
    # The player's own estimate of their rating, asked once at sign-up and
    # optional (issue #862, ADR 0150), and when they gave it. Never a seed:
    # nothing that rates, ranks, or replays reads it. Given once, by the time
    # the Player is created: after that the player may only remove it
    # (``update_profile``). A removal, Account deletion, and the under-13
    # removal clear both. Only the player sees it, with one exception: the
    # maintainer's private evaluation export for scoring (ADR 0157). Plain,
    # like ``RatingState.rating``: it identifies nobody, and the database can
    # check it.
    estimated_rating = models.DecimalField(
        max_digits=3,
        decimal_places=2,
        null=True,
        blank=True,
        validators=_ESTIMATED_RATING_VALIDATORS,
        error_messages=_ESTIMATED_RATING_MESSAGES,
    )
    estimated_rating_given_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.CheckConstraint(
                # Refuses "" and whitespace only.
                condition=~Q(display_name__regex=r"^\s*$"),
                name="players_player_display_name_not_empty",
            ),
            models.CheckConstraint(
                condition=_ESTIMATED_RATING_IN_RANGE,
                name="players_player_estimated_rating_in_range",
            ),
            models.CheckConstraint(
                condition=Q(
                    estimated_rating__isnull=True,
                    estimated_rating_given_at__isnull=True,
                )
                | Q(
                    estimated_rating__isnull=False,
                    estimated_rating_given_at__isnull=False,
                ),
                name="players_player_estimated_rating_with_its_time",
            ),
        ]
        permissions = (
            (
                "view_personal_data",
                "Can view a player's first and last name, birth year and "
                "month, and gender division",
            ),
            (
                "remove_underage_player",
                "Can remove the personal data of a player found to be under 13",
            ),
            (
                "remove_picture",
                "Can remove a player's profile picture and close picture reports",
            ),
        )

    def __str__(self) -> str:
        # The OPEN Code, never a name (ADR 0009).
        return self.public_code

    def save(self, *args: Any, **kwargs: Any) -> None:
        """Check the encrypted fields, then save.

        The database cannot check an encrypted value, so this applies the
        rules its check constraints did (ADR 0046) on every save, to the
        fields an ``update_fields`` save names. Raw writes
        (``QuerySet.update``, ``bulk_create``, raw SQL, ``loaddata``) skip
        it. ``update_fields`` is read once, so a one-shot iterable reaches
        the check and Django's save as the same set. A new Player without a
        birth year or month is refused: the columns allow NULL only for
        Account deletion (ADR 0048) and the under-13 removal (ADR 0059).
        """
        update_fields = kwargs.get("update_fields")
        if update_fields is not None:
            update_fields = frozenset(update_fields)
            kwargs["update_fields"] = update_fields
        self._check_encrypted_fields(
            ENCRYPTED_CHECKED_FIELDS if update_fields is None else update_fields
        )
        if self._state.adding:
            # The columns allow NULL only for Account deletion (ADR 0048)
            # and the under-13 removal (ADR 0059).
            missing = {
                name: [ValidationError(_BIRTH_REQUIRED)]
                for name in BIRTH_FIELDS
                if getattr(self, name) is None
            }
            if missing:
                raise ValidationError(missing)
        super().save(*args, **kwargs)

    def _check_encrypted_fields(self, fields: Collection[str]) -> None:
        """Refuse a bad birth year or month, name, or gender division.

        A birth year or month must be an int in range, a first or last name
        text within the field's ``max_length``, and a gender division text and
        one of the stored values (each within its ``max_length``). A None value is
        left alone: the columns allow NULL only for Account deletion and
        the under-13 removal (ADR 0059), and ``save()`` refuses a new Player without a birth year or month. Messages are the model's fixed
        ones, never the value.
        """
        errors: dict[str, list[ValidationError]] = {}
        for name in ENCRYPTED_CHECKED_FIELDS:
            value = getattr(self, name)
            if name not in fields or value is None:
                continue
            if name in BIRTH_FIELDS and not _is_int(value):
                errors[name] = [ValidationError(_WHOLE_NUMBER)]
                continue
            if name in ENCRYPTED_TEXT_FIELDS and not isinstance(value, str):
                errors[name] = [ValidationError(_NOT_TEXT)]
                continue
            if name == "gender_division":
                # Every stored value is within max_length.
                if value not in _STORED_DIVISIONS:
                    errors[name] = [ValidationError(_CHOICE_MESSAGES["invalid_choice"])]
                continue
            field = self._meta.get_field(name)
            assert isinstance(field, models.Field)  # noqa: S101 - for mypy: the names are the model's own fields
            try:
                field.run_validators(value)
            except ValidationError as error:
                errors[name] = error.error_list
        if errors:
            raise ValidationError(errors)

    def clean_fields(self, exclude: Collection[str] | None = None) -> None:
        """Normalize and check the input before Django's field validation.

        None clears an optional text field. A text field refuses a value
        that is not a string (None aside). Text is stripped first, so
        max_length counts the stored value. Control characters and
        lone surrogates are refused: Postgres cannot store NUL, and a
        surrogate cannot be encoded. Birth year and month
        must be real ints: Django's own conversion would truncate a float,
        accept a bool, or overflow on infinity.
        """
        skip = set(exclude or ())
        errors: dict[str, list[ValidationError]] = {}
        for name in OPTIONAL_TEXT_FIELDS:
            if name not in skip and getattr(self, name) is None:
                setattr(self, name, "")
        for name in STRING_FIELDS:
            value = getattr(self, name)
            if name not in skip and value is not None and not isinstance(value, str):
                errors[name] = [ValidationError(_NOT_TEXT)]
        for name in TEXT_FIELDS:
            value = getattr(self, name)
            if name in skip or name in errors or not isinstance(value, str):
                continue
            value = value.strip()
            setattr(self, name, value)
            if has_refused_character(value):
                errors[name] = [ValidationError(CONTROL_CHARACTER_MESSAGE)]
        for name in BIRTH_FIELDS:
            value = getattr(self, name)
            if name in skip or value is None:
                continue
            if isinstance(value, bool) or not isinstance(value, int):
                errors[name] = [ValidationError(_WHOLE_NUMBER)]
        try:
            super().clean_fields(exclude=skip | set(errors))
        except ValidationError as error:
            errors = error.update_error_dict(errors)
        if errors:
            raise ValidationError(errors)

    def clean(self) -> None:
        self._clean_rules(None)

    def validate_changes(self, fields: Collection[str]) -> None:
        """Like ``full_clean()``, with the content rules on ``fields`` only.

        A profile change uses this, so a stored value that a later rule (or
        newer Unicode data) refuses does not block an edit to another
        field. Fields not in ``fields`` get no field or content checks.
        Uniqueness and database constraints still run on the whole record,
        skipping only fields that failed the checks above.
        """
        changed = set(fields)
        unchanged = [
            field.name
            for field in self._meta.concrete_fields
            if field.name not in changed
        ]
        errors: dict[str, list[ValidationError]] = {}
        try:
            self.clean_fields(exclude=unchanged)
        except ValidationError as error:
            errors = error.update_error_dict(errors)
        try:
            self._clean_rules(changed)
        except ValidationError as error:
            errors = error.update_error_dict(errors)
        try:
            self.validate_unique(exclude=list(errors))
        except ValidationError as error:
            errors = error.update_error_dict(errors)
        try:
            self.validate_constraints(exclude=list(errors))
        except ValidationError as error:
            errors = error.update_error_dict(errors)
        if errors:
            raise ValidationError(errors)

    def _clean_rules(self, fields: Collection[str] | None) -> None:
        """The model-level rules, for ``fields`` only, or all when None."""
        errors: dict[str, str] = {}
        name_changed = fields is None or "display_name" in fields
        if name_changed and not has_visible_character(self.display_name):
            errors["display_name"] = "Enter a display name."
        for name in NAME_FIELDS:
            value = getattr(self, name)
            checked = fields is None or name in fields
            # None is field validation's to report (blank=False).
            if checked and isinstance(value, str) and not has_visible_character(value):
                errors[name] = NAME_REQUIRED_MESSAGES[name]
        birth_changed = fields is None or not set(BIRTH_FIELDS).isdisjoint(fields)
        if birth_changed and self._birth_month_is_in_the_future():
            errors["birth_month"] = FUTURE_BIRTH_MONTH_MESSAGE
        elif birth_changed and self._is_under_minimum_age():
            # A fixed message, with no age in it (issue #114).
            errors["birth_month"] = UNDER_MINIMUM_AGE_MESSAGE
        if errors:
            raise ValidationError(errors)

    def _birth_month_is_in_the_future(self) -> bool:
        year, month = self.birth_year, self.birth_month
        if not _is_int(year) or not _is_int(month) or not 1 <= month <= 12:
            # Field validation reports a missing or malformed value, so a
            # month out of range never gets the future message, which the
            # Player create endpoint treats as a refusal (issue #225).
            return False
        today = timezone.localdate()
        return (year, month) > (today.year, today.month)

    def _is_under_minimum_age(self) -> bool:
        """Under 13 on the age limit date (``apps.players.age``)."""
        year, month = self.birth_year, self.birth_month
        if not _is_int(year) or not _is_int(month) or not 1 <= month <= 12:
            # Field validation reports a missing or malformed value.
            return False
        return not is_old_enough(year, month)


def normalize_input(name: str, value: object) -> object:
    """``value`` for field ``name`` after the normalization validation applies.

    None becomes "" for an optional text field, and text fields are
    stripped. A profile change compares the result with the stored value
    to tell whether a submitted field changed.
    """
    if value is None and name in OPTIONAL_TEXT_FIELDS:
        return ""
    if name in TEXT_FIELDS and isinstance(value, str):
        return value.strip()
    return value


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def has_refused_character(value: str) -> bool:
    """True when ``value`` holds a control character or a lone surrogate.

    Postgres cannot store NUL, and a surrogate cannot be encoded as UTF-8.
    """
    return any(unicodedata.category(char) in _REFUSED_CATEGORIES for char in value)


def has_visible_character(value: object) -> bool:
    """True when ``value`` has at least one character that renders.

    That is a letter, number, punctuation mark, or symbol (L*, N*, P*,
    S*), or a character unassigned in Python's Unicode data (Cn, which
    holds newer scripts and emoji), other than a filler that renders
    blank. Spaces, control and format characters, combining marks, and
    private-use characters do not count on their own, though they may
    appear next to one that does.
    """
    if not isinstance(value, str):
        return False
    return any(
        unicodedata.category(char).startswith(_VISIBLE_CATEGORY_GROUPS)
        and char not in _FILLERS
        for char in value
    )


class PlayerPrivacy(_LinkMessagesModel, models.Model):
    """Who may see each of a Player's other profile details.

    There is no setting for the display name: once Ratings are published,
    every signed-in Account sees it (ADR 0002). Nor for confirmed match
    history, rating history, or current Ratings: every signed-in, active
    Account sees them while the player's Account is active
    (``shown_to_signed_in``, ADR 0097). Their old settings stay as
    deprecated columns (``DEPRECATED_PRIVACY_SETTINGS``), outside
    ``SETTINGS`` and ``FIELDS``. The rating card has none either: it shows
    only on an app the player linked (ADR 0149). ``search_visibility`` (#323)
    decides whether the player appears in player search; it,
    ``city_region_visibility``, ``ranking_visibility``,
    ``gender_division_visibility``, ``picture_visibility``, and
    ``club_visibility`` cannot be widened while the player is
    13 to 17 (``update_privacy``). The two
    ranking settings (#322, ADR 0077, ADR 0103) are read only by
    ``apps.ratings.rankings.ranking_candidates``, except that
    ``apps.insights.group_standing`` reads the player's own
    ``ranking_visibility``, only to say why they have no group standing
    (#738, ADR 0168); the deprecated ``division_ranking_visibility`` is read
    by nothing (ADR 0103).
    """

    SETTINGS: ClassVar[tuple[str, ...]] = PRIVACY_SETTINGS
    # The settings and ``name_format``: every field ``update_privacy()``
    # changes.
    FIELDS: ClassVar[tuple[str, ...]] = PRIVACY_FIELDS

    player = models.OneToOneField(
        Player,
        on_delete=models.CASCADE,
        primary_key=True,
        related_name="privacy",
        error_messages={"invalid": "Choose an existing player."},
    )
    city_region_visibility = models.CharField(
        max_length=16,
        choices=Visibility,
        default=Visibility.SIGNED_IN,
        error_messages=_CHOICE_MESSAGES,
    )
    # Deprecated (ADR 0097): read by nothing, no longer in the API or
    # ``SETTINGS``. ``create_player()`` still writes it for code running
    # during the deploy. A follow-up migration drops it.
    match_history_visibility = models.CharField(
        max_length=16,
        choices=Visibility,
        default=Visibility.SIGNED_IN,
        error_messages=_CHOICE_MESSAGES,
    )
    # Deprecated (ADR 0097): no longer in the API or ``SETTINGS``, and read
    # by nothing since ADR 0123. ``create_player()`` still writes it, so the
    # previous release behaves the same during a deploy. A later change may
    # drop it.
    rating_history_visibility = models.CharField(
        max_length=16,
        choices=Visibility,
        default=Visibility.SIGNED_IN,
        error_messages=_CHOICE_MESSAGES,
    )
    stats_visibility = models.CharField(
        max_length=16,
        choices=Visibility,
        default=Visibility.SIGNED_IN,
        error_messages=_CHOICE_MESSAGES,
    )
    # Who sees the player's Clubs (#884, ADR 0173): their home club on their
    # profile, and the player in each Club's member list and ranking (#886,
    # ADR 0175). It also keeps a match out of a Club's match list, whether
    # the match names the Club (#887, ADR 0176) or only its Event does (#905,
    # ADR 0177), and whether or not the player is a member. It replaces
    # ``home_club_visibility`` and keeps its column, so every stored choice
    # stays and the previous release works on the same value; a later
    # release may rename the column. A player aged 13 to 17 cannot widen it
    # (``update_privacy()``), and nothing changes it at 18. Its model default
    # is private, so a row made outside ``create_player()`` fails closed;
    # ``create_player()`` sets it for an adult.
    club_visibility = models.CharField(
        max_length=16,
        choices=Visibility,
        default=Visibility.PRIVATE,
        db_column="home_club_visibility",
        error_messages=_CHOICE_MESSAGES,
    )
    # Deprecated (ADR 0097): no longer in the API or ``SETTINGS``, and read
    # by nothing since ADR 0123. ``create_player()`` still writes it (private
    # for a player created at 13 to 17, signed-in for an adult), so the
    # previous release behaves the same during a deploy. A later change may
    # drop it.
    rating_visibility = models.CharField(
        max_length=16,
        choices=Visibility,
        default=Visibility.PRIVATE,
        error_messages=_CHOICE_MESSAGES,
    )
    # The gender division, and the age with its group, on the profile
    # (issues #404 and #563). ``age_group_visibility`` covers both. Each
    # also decides whether the community ratings by that detail count the
    # player, from the next release (#733, ADR 0153), and private ends the
    # player's own group standing by that detail at once (#738, ADR 0168).
    # The gender division setting also covers the doubles category stats
    # another Account sees (ADR 0097), so a player aged 13 to 17 cannot
    # widen it (``update_privacy``, PR #487); the age is an ordinary
    # setting. Their model default is private, so a row made outside
    # ``create_player()`` fails closed; ``create_player()`` sets them for an
    # adult.
    gender_division_visibility = models.CharField(
        max_length=16,
        choices=Visibility,
        default=Visibility.PRIVATE,
        error_messages=_CHOICE_MESSAGES,
    )
    age_group_visibility = models.CharField(
        max_length=16,
        choices=Visibility,
        default=Visibility.PRIVATE,
        error_messages=_CHOICE_MESSAGES,
    )
    # Whether the player appears in player search (issue #323, ADR 0018):
    # ``SIGNED_IN`` for found, ``PRIVATE`` for left out, to every viewer,
    # the player included. A Club's member list, member count, and ranking
    # leave the player out too (#884, #886). It hides nothing else: the
    # player can still be named in a match by OPEN Code, and in the matches a
    # Club lists (#887). A player aged 13 to 17 cannot widen it
    # (``update_privacy()``), and nothing changes it at 18. Its model
    # default is private, so a row made outside ``create_player()`` fails
    # closed; ``create_player()`` sets it for an adult.
    search_visibility = models.CharField(
        max_length=16,
        choices=Visibility,
        default=Visibility.PRIVATE,
        error_messages=_CHOICE_MESSAGES,
    )
    # Which rankings the player appears in (issue #322, ADR 0077). Read
    # only by ``apps.ratings.rankings.ranking_candidates``, except that
    # ``apps.insights.group_standing`` reads the player's own
    # ``ranking_visibility``, only to say why they have no group standing
    # (#738, ADR 0168).
    # ``ranking_visibility`` is the main switch: at ``PRIVATE`` the player
    # is in no ranking, whatever the other says. ``area_ranking_visibility``
    # covers rankings with a region or city filter. A Club's ranking (#886,
    # ADR 0175) needs ``ranking_visibility``, ``club_visibility``, and
    # ``search_visibility``, and does not read the area setting. ``ranking_visibility``
    # cannot be widened while the player is 13 to 17 (``update_privacy()``,
    # ADR 0097), so it keeps them out of every ranking; the area setting has
    # no effect while it is private, and has no lock. Leaving a ranking changes no rating
    # and hides no match. ``ranking_visibility`` also decides the rating
    # percentile (#57, ADR 0109): at ``PRIVATE`` the player has none and
    # their rating counts in nobody else's, read through
    # ``ranking_candidates`` too. It also decides whether the player counts
    # in any community chart about players (#723, #733, ADR 0153), from its
    # next release, and private ends the player's own group standings at
    # once. Their model default is private, so a row made
    # outside ``create_player()`` (and every row that existed before them)
    # starts out of every ranking; ``create_player()`` sets them for an
    # adult.
    ranking_visibility = models.CharField(
        max_length=16,
        choices=Visibility,
        default=Visibility.PRIVATE,
        error_messages=_CHOICE_MESSAGES,
    )
    area_ranking_visibility = models.CharField(
        max_length=16,
        choices=Visibility,
        default=Visibility.PRIVATE,
        error_messages=_CHOICE_MESSAGES,
    )
    # Deprecated (ADR 0103, ``DEPRECATED_PRIVACY_SETTINGS``): it covered the
    # men's and women's doubles rankings, which no longer exist. Read by
    # nothing; written by ``create_player()`` and Account deletion only. A
    # later release drops the column.
    division_ranking_visibility = models.CharField(
        max_length=16,
        choices=Visibility,
        default=Visibility.PRIVATE,
        error_messages=_CHOICE_MESSAGES,
    )
    # Who sees the player's profile picture (#169, ADR 0107). A player
    # aged 13 to 17 cannot widen it (``update_privacy()``), and nothing
    # changes it at 18. Its model and database default is private, so a row
    # made outside ``create_player()``, or by the release before this one
    # during a deploy, fails closed; ``create_player()`` sets it for an
    # adult.
    picture_visibility = models.CharField(
        max_length=16,
        choices=Visibility,
        default=Visibility.PRIVATE,
        db_default=Visibility.PRIVATE,
        error_messages=_CHOICE_MESSAGES,
    )
    # How the display name shows the last name (issue #354, ADR 0062).
    # ``create_player()`` sets ``FULL`` for an adult; the model default is
    # the more private format, so a row made outside it fails closed. A
    # player aged 13 to 17 cannot change it to ``FULL``
    # (``update_privacy()``), and nothing changes it at 18.
    name_format = models.CharField(
        max_length=32,
        choices=NameFormat,
        default=NameFormat.FIRST_LAST_INITIAL,
        error_messages=_CHOICE_MESSAGES,
    )

    class Meta:
        verbose_name = "player privacy settings"
        verbose_name_plural = "player privacy settings"
        constraints: ClassVar[list[models.BaseConstraint]] = [
            *(
                models.CheckConstraint(
                    condition=Q(**{f"{name}__in": Visibility.values}),
                    name=f"players_playerprivacy_{name}_valid",
                )
                for name in (*PRIVACY_SETTINGS, *DEPRECATED_PRIVACY_SETTINGS)
            ),
            models.CheckConstraint(
                condition=Q(name_format__in=NameFormat.values),
                name="players_playerprivacy_name_format_valid",
            ),
        ]

    def __str__(self) -> str:
        # The OPEN Code, never a name (ADR 0009).
        return self.player.public_code

    def shown_to_signed_in(self, viewer: "_User | AnonymousUser | None") -> bool:
        """True when ``viewer`` may see what every signed-in Account sees.

        That is the player's confirmed match history, rating history, and
        current Ratings (ADR 0097), with no setting. Nobody signed out or
        inactive sees them. The player's own Account always does. Another
        Account does only while the player's Account is active: ADR 0002
        shows a Player's name only then, so its other details must not
        outlast it. Reads no age.
        """
        if viewer is None or not viewer.is_authenticated or not viewer.is_active:
            return False
        if viewer.pk == self.player.account_id:
            return True
        return bool(self.player.account.is_active)

    def visible_to(self, setting: str, viewer: "_User | AnonymousUser | None") -> bool:
        """True when ``viewer`` may see the detail ``setting`` covers.

        ``shown_to_signed_in`` must hold, and another Account than the
        player's own needs the setting at ``SIGNED_IN``. A deprecated
        setting (``DEPRECATED_PRIVACY_SETTINGS``) is refused like an
        unknown one.
        """
        if setting not in self.SETTINGS:
            raise ValueError(f"{setting} is not a privacy setting.")
        if not self.shown_to_signed_in(viewer):
            return False
        if viewer is not None and viewer.pk == self.player.account_id:
            return True
        return bool(getattr(self, setting) == Visibility.SIGNED_IN)


class ClubMembership(_LinkMessagesModel, models.Model):
    """A player's own word that they belong to a Club (#884, ADR 0173).

    Create and delete it only through ``apps.players.memberships``. It is
    self-declared: nobody approves it, it gives no right over a match, and it
    is not a Club Role (``clubs.ClubRole``), which says who manages the
    Club. Who else may see it is only in that module too. No admin shows whose it is: the Club's
    delete page counts memberships and lists each by its number only.
    """

    player = models.ForeignKey(
        Player,
        on_delete=models.CASCADE,
        related_name="club_memberships",
        error_messages={"invalid": "Choose an existing player."},
    )
    club = models.ForeignKey(
        "clubs.Club",
        on_delete=models.CASCADE,
        related_name="memberships",
        error_messages={"invalid": "Choose an existing club."},
    )
    # For a home club chosen before memberships existed, when the migration
    # ran: OPEN does not know when the player chose it.
    joined_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["club", "player"],
                name="players_clubmembership_unique_pair",
            ),
        ]

    def __str__(self) -> str:
        # The row id only: which Club a player joined is identifying.
        return f"Club membership {self.pk}"


class SignupHold(_LinkMessagesModel, models.Model):
    """The details a new Account gave at signup, until its Player exists
    (issue #476, ADR 0094).

    Signup writes one row for the new Account, in the transaction that
    creates it, so the Player can be made on any device: when the login
    address is verified while the signup password stands, or by the
    Player create endpoint. The row is
    deleted once the Player exists, by Account deletion, and by a daily
    sweep ``SIGNUP_HOLD_DAYS`` after signup, whether or not the Account
    verified. No admin shows it. ``GET /api/v1/me/signup-details`` returns
    its details, never the password marker, to its own Account once the
    login address is verified.
    """

    account = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="signup_hold",
        error_messages={"invalid": "Choose an existing account."},
    )
    # Encrypted as on Player (ADR 0046). Signup already checked them.
    first_name = EncryptedCharField(max_length=DISPLAY_NAME_MAX_LENGTH)
    last_name = EncryptedCharField(max_length=DISPLAY_NAME_MAX_LENGTH)
    birth_year = EncryptedPositiveSmallIntegerField()
    # Never the day (ADR 0009).
    birth_month = EncryptedPositiveSmallIntegerField()
    gender_division = EncryptedCharField(max_length=8, choices=GenderDivision)
    # Plain, as on Player.
    city = models.CharField(max_length=100, blank=True)
    region = models.CharField(max_length=100, blank=True)
    # The player's own estimated rating (issue #862), as on Player. It was
    # given at ``created_at``.
    estimated_rating = models.DecimalField(
        max_digits=3,
        decimal_places=2,
        null=True,
        blank=True,
        validators=_ESTIMATED_RATING_VALIDATORS,
        error_messages=_ESTIMATED_RATING_MESSAGES,
    )
    # The Account's ``get_session_auth_hash()`` at signup: an HMAC of the
    # password hash, never the password. Verification makes the Player
    # only while it still matches, so details a stranger gave for someone
    # else's address are never applied after the owner resets the
    # password (ADR 0094). Not personal data.
    password_marker = models.CharField(max_length=128)
    # The sweep deletes rows by this time.
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.CheckConstraint(
                condition=_ESTIMATED_RATING_IN_RANGE,
                name="players_signuphold_estimated_rating_in_range",
            ),
        ]

    def __str__(self) -> str:
        # The row id only, never a value (ADR 0009).
        return f"Signup hold {self.pk}"


class PictureReportReason(models.TextChoices):
    """Why an Account reports a player's profile picture (#169, ADR 0107).

    No free text: a report holds one of these and nothing the reporter
    wrote (ADR 0037's pattern).
    """

    SEXUAL_CONTENT = "sexual_content", "Sexual content"
    VIOLENCE_OR_HATE = "violence_or_hate", "Violence or hate"
    NOT_THIS_PLAYER = "not_this_player", "Not a picture of this player"
    OTHER = "other", "Other"


class PictureReport(_LinkMessagesModel):
    """An Account's report of a player's profile picture to OPEN Moderators.

    Create and close it only through ``apps.players.picture_reports``,
    which checks the actor and records an Audit Event. A report is open
    while ``closed_at`` is empty; an Account has at most one open report
    per player (a partial unique constraint). It stores the version of the
    picture it was about, never the picture or its key. A replace or the
    player's own removal leaves open reports open (ADR 0107); a
    moderator's removal or block closes every open report on the player,
    and so do Account deletion and the under-13 removal.

    The reporter is held here and in the Audit Event's actor only. No API
    response or email names them; the admin shows them to moderators as
    their Player's OPEN Code.
    """

    # CASCADE: Account deletion keeps a Player it cannot delete, and
    # deletes a Player nothing protects; its reports go with it.
    player = models.ForeignKey(
        Player,
        on_delete=models.CASCADE,
        related_name="picture_reports",
        error_messages={"invalid": "Choose an existing player."},
    )
    # CASCADE: the row follows the Account's retention (ADR 0009). The
    # Audit Event's actor (PROTECT) keeps the Account row while it exists,
    # so Account deletion deletes these rows itself.
    reporter = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="+",
        error_messages={"invalid": "Choose an existing account."},
    )
    reason = models.CharField(
        max_length=32,
        choices=PictureReportReason,
        error_messages=_CHOICE_MESSAGES,
    )
    # The version token of the reported picture, so a moderator sees it
    # only while it is still the player's current picture.
    picture_version = models.CharField(max_length=32)
    created_at = models.DateTimeField(auto_now_add=True)
    closed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        default_permissions = ("view",)
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["player", "reporter"],
                condition=Q(closed_at__isnull=True),
                name="players_one_open_picture_report_per_account",
                violation_error_message=(
                    "This account already has an open report on this picture."
                ),
            ),
            models.CheckConstraint(
                condition=Q(reason__in=PictureReportReason.values),
                name="players_picturereport_reason_valid",
            ),
        ]

    def __str__(self) -> str:
        # The row id only: never the player or the reporter.
        return f"Picture report {self.pk}"

    @property
    def is_open(self) -> bool:
        return self.closed_at is None


class PictureDeletion(models.Model):
    """A stored picture whose objects are still to be deleted (ADR 0107).

    ``apps.players.pictures`` adds one in the transaction that replaces or
    removes a picture; the ``delete_removed_pictures`` task deletes every
    size under ``key`` after commit and then the row, and the daily sweep
    retries what is left. No link to a Player or Account: the key holds no
    row id, code, or name, and the row outlives Account deletion only
    until the task runs.
    """

    key = models.CharField(max_length=32, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)
    attempts = models.PositiveIntegerField(default=0, db_default=0)

    def __str__(self) -> str:
        # The row id only, never the key.
        return f"Picture deletion {self.pk}"
