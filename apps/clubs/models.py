"""Clubs, Organizers, and the roles that link Accounts to them.

An Organizer's verified status is security-sensitive (CLAUDE.md, hard rule
8): change it only through ``apps.clubs.services``, which checks the actor
and records an Audit Event. The permission rules that use the roles here
are in ``apps.matches.permissions``.
"""

import unicodedata
from collections.abc import Collection
from typing import Any, ClassVar, Self

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import FieldDoesNotExist, ValidationError
from django.db import connection, models, transaction
from django.db.models import Q
from django.db.models.functions import Lower, Now

from apps.audit.access import AccessChange, Actor, AuditedAccessModel
from apps.audit.models import AuditAction
from apps.clubs.invites import InviteModel, refuse_account
from apps.public_ids.codes import CodeType
from apps.public_ids.models import PublicCodeModel

# Messages never include the submitted value (CLAUDE.md, API). Django's
# defaults for these keys do.
_CHOICE_MESSAGES = {"invalid_choice": "Choose one of the listed options."}
_CONTROL_CHARACTER = "Remove control or invalid characters."
_NOT_TEXT = "Enter text."
# An unknown id, or an id of the wrong type, on a link (_LinkMessagesModel).
_ORGANIZER_MESSAGES = {"invalid": "Choose an existing organizer."}
_ACCOUNT_MESSAGES = {"invalid": "Choose an existing account."}
_CLUB_MESSAGES = {"invalid": "Choose an existing club."}
# Written only by apps.clubs.services (verification, the trial start, and
# the accepted evidence level, #372) and apps.clubs.trials (the trial end,
# #371).
VERIFICATION_FIELDS = (
    "verified_at",
    "verified_by",
    "trial_ended_at",
    "trial_days",
    "evidence_level",
)
# Written only by apps.clubs.self_service.set_listing, and turned off by
# apps.clubs.services.unverify_organizer and Account deletion (#539), never
# by a full save(), so a stale instance cannot list an Organizer again
# after it was turned off.
LISTING_FIELDS = ("listed",)
# Written only by apps.clubs.self_service.close_organizer (#889), never by a
# full save(), so an instance loaded before a close cannot reopen it.
CLOSE_FIELDS = ("closed_at",)
# Written only by apps.clubs.club_moderation (#888, ADR 0171), never by a
# full save(), so an instance loaded before a take down or a moderator's
# rename cannot undo it.
CLUB_MODERATION_FIELDS = ("taken_down_at", "name_locked")
# What only ``apps.clubs.club_pictures`` may set on a Club (#885).
CLUB_PICTURE_FIELDS = ("picture_key", "picture_version", "picture_upload_blocked")
# The name a closed Organizer (#889), or one whose only member's Account was
# deleted (apps.accounts.deletion), holds: a name may be a person's (ADR
# 0009).
REMOVED_ORGANIZER_NAME = "Removed organizer"
# Fixed text, never a value.
CLOSED_ORGANIZER_MESSAGE = "This organizer is closed."
MISSING_ORGANIZER_MESSAGE = "The organizer no longer exists."
# The permission to verify and unverify an Organizer, which also lets a
# moderator close Organizer Reports (apps.clubs.reports).
VERIFY_PERMISSION = "clubs.verify_organizer"
# The permission to view Organizer Reports in the admin (the Moderator
# group holds it). The Organizer page's moderator review needs it too.
REPORT_VIEW_PERMISSION = "clubs.view_organizerreport"
# The permission to rename, take down, and put back a Club and to close Club
# Reports (apps.clubs.club_moderation, #888), and to remove a Club's picture,
# block further uploads, and close Club Picture Reports
# (apps.clubs.club_pictures, #885).
MODERATE_CLUB_PERMISSION = "clubs.moderate_club"
# The permission to view Organizer Verification Requests in the admin
# (the Moderator group holds it).
VERIFICATION_REQUEST_VIEW_PERMISSION = "clubs.view_organizerverificationrequest"
_VERIFIER_MEMBER = "The account that verified this organizer cannot be its member."
VERIFIED_DELETE_MESSAGE = "A verified organizer cannot be deleted: unverify it first."
# An admin role needs an active Account with a verified login address
# (#232, ADR 0057). Fixed text, never the address.
ADMIN_ACCOUNT_MESSAGE = (
    "An admin needs an active account with a verified email address."
)
# Control characters (Postgres cannot store NUL) and lone surrogates
# (not encodable as UTF-8).
_REFUSED_CATEGORIES = frozenset({"Cc", "Cs"})


def _clean_text_fields(
    instance: models.Model,
    names: Collection[str],
    skip: Collection[str],
) -> dict[str, list[ValidationError]]:
    """Strip the named text fields and refuse control characters.

    Returns the errors by field name. A value that is not a string is
    refused, since Django's own conversion would turn any value into text.
    """
    errors: dict[str, list[ValidationError]] = {}
    for name in names:
        if name in skip:
            continue
        value = getattr(instance, name)
        if not isinstance(value, str):
            errors[name] = [ValidationError(_NOT_TEXT)]
            continue
        value = value.strip()
        setattr(instance, name, value)
        if any(unicodedata.category(char) in _REFUSED_CATEGORIES for char in value):
            errors[name] = [ValidationError(_CONTROL_CHARACTER)]
    return errors


def admin_rule_applies(row: models.Model, account_id: object, role: str) -> bool:
    """Whether the admin role rule applies to ``row``: it is new, or its
    stored account or role differs (#232). An untouched admin row whose
    Account was deactivated later stays valid, so its parent can still be
    saved in the admin."""
    if row.pk is None:
        return True
    stored = (
        type(row)._base_manager.filter(pk=row.pk).values("account_id", "role").first()
    )
    if stored is None:
        return True
    return bool(str(stored["account_id"]) != str(account_id) or stored["role"] != role)


def admin_account_refused(account_id: int | str) -> bool:
    """Whether the Account ``account_id`` exists and may not hold an admin
    role: inactive, or without a verified login address
    (``has_verified_login_address``). Read from the database. False for
    an unknown or malformed id, which field validation reports."""
    # Imported here: allauth's models load after this module's app.
    from apps.accounts.addresses import has_verified_login_address

    try:
        account = (
            get_user_model()
            .objects.filter(pk=account_id)
            .only("pk", "email", "is_active")
            .first()
        )
    except (TypeError, ValueError, ValidationError):
        return False
    if account is None:
        return False
    return not (account.is_active and has_verified_login_address(account))


def not_held(prefix: str = "") -> Q:
    """Organizer Members whose New Member Hold is over or never applied
    (#232, ADR 0057), as a filter. ``prefix`` is the lookup path to the
    member (``"event__organizer__members__"``), empty on the member's own
    queryset. Compared with the database's ``Now()``. Every rule that
    grants Organizer or admin authority adds it."""
    return Q(**{f"{prefix}hold_ends_at__isnull": True}) | Q(
        **{f"{prefix}hold_ends_at__lte": Now()}
    )


class _LinkMessagesModel(models.Model):
    """Gives each link's own ``invalid`` message for an id of the wrong type.

    ``ForeignKey.to_python`` converts the id with the target's primary key
    field, whose message repeats the submitted value (CLAUDE.md, API).
    """

    class Meta:
        abstract = True

    def clean_fields(self, exclude: Collection[str] | None = None) -> None:
        try:
            super().clean_fields(exclude=exclude)
        except ValidationError as error:
            errors: dict[str, list[ValidationError]] = {}
            for name, field_errors in error.error_dict.items():
                field = _foreign_key(self, name)
                errors[name] = [
                    ValidationError(field.error_messages["invalid"], code="invalid")
                    if field is not None and item.code == "invalid"
                    else item
                    for item in field_errors
                ]
            raise ValidationError(errors) from None


def _foreign_key(
    instance: models.Model, name: str
) -> models.ForeignKey[models.Model, models.Model] | None:
    try:
        field = instance._meta.get_field(name)
    except FieldDoesNotExist:
        return None
    return field if isinstance(field, models.ForeignKey) else None


class _CleanedTextModel(PublicCodeModel):
    """Strips and checks ``TEXT_FIELDS`` before Django's field validation."""

    TEXT_FIELDS: ClassVar[tuple[str, ...]] = ()

    class Meta:
        abstract = True

    def clean_fields(self, exclude: Collection[str] | None = None) -> None:
        skip = set(exclude or ())
        errors = _clean_text_fields(self, self.TEXT_FIELDS, skip)
        try:
            super().clean_fields(exclude=skip | set(errors))
        except ValidationError as error:
            errors = error.update_error_dict(errors)
        if errors:
            raise ValidationError(errors)


class VerifiedOrganizerDelete(ValueError):
    """A delete was refused because an Organizer is verified."""

    def __init__(self, public_codes: list[str]) -> None:
        super().__init__(VERIFIED_DELETE_MESSAGE)
        self.public_codes = public_codes


class MemberRole(models.TextChoices):
    """A role an Account holds at an Organizer."""

    ADMIN = "admin", "Admin"
    MATCH_MANAGER = "match_manager", "Match manager"


class EvidenceLevel(models.TextChoices):
    """The evidence a moderator accepted to verify an Organizer (#372,
    ADR 0064). Only these two exist: a new one needs an ADR."""

    # Domain or website control (a passed domain check, #373), plus basic.
    STRONG = "strong", "Strong"
    # A public event listing and a grant from a Club the request names.
    BASIC = "basic", "Basic"


class CheckState(models.TextChoices):
    """Where an automated check on a Verification Request stands (#373)."""

    NOT_RUN = "not_run", "Not run"
    PASSED = "passed", "Passed"
    FAILED = "failed", "Failed"


class SubmissionMethod(models.TextChoices):
    """How an Organizer will submit its results (#372)."""

    CSV = "csv", "CSV upload"
    PLATFORM = "platform", "A platform"
    OWN_INTEGRATION = "own_integration", "Its own integration"


class ClubRoleKind(models.TextChoices):
    """A role an Account holds at a Club. A Club has only admins (ADR 0021)."""

    ADMIN = "admin", "Admin"


class Club(_CleanedTextModel):
    """A place or group where players play (CONTEXT.md, Club)."""

    public_code_type = CodeType.CLUB
    TEXT_FIELDS: ClassVar[tuple[str, ...]] = ("name", "city", "region")

    name = models.CharField(max_length=200)
    city = models.CharField(max_length=100, blank=True)
    region = models.CharField(max_length=100, blank=True)
    # When a moderator took it down (#888, ADR 0171); empty while it is
    # shown. What that hides is in apps.clubs.visibility.
    taken_down_at = models.DateTimeField(null=True, blank=True, editable=False)
    # Whether a moderator set the name, so the Club's admins cannot change
    # it back (#888). The database default keeps an insert that does not
    # name the column (older code, during a deploy) working.
    name_locked = models.BooleanField(default=False, db_default=False, editable=False)
    # The Club's picture (#885, ADR 0172), as on Player: a random key for
    # its stored objects, which never leaves the server, and a random
    # version for its address, both new on every upload and "" when there is
    # none. A photo can show people, so it is treated as personal data.
    picture_key = models.CharField(
        max_length=32, blank=True, default="", db_default="", editable=False
    )
    picture_version = models.CharField(
        max_length=32, blank=True, default="", db_default="", editable=False
    )
    # Set with a moderator's removal: the Club's admins cannot upload again.
    picture_upload_blocked = models.BooleanField(
        default=False, db_default=False, editable=False
    )

    class Meta:
        permissions = (("moderate_club", "Can rename, take down, or put back a club"),)
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.CheckConstraint(
                # Refuses "" and whitespace only.
                condition=~Q(name__regex=r"^\s*$"),
                name="clubs_club_name_not_empty",
            ),
        ]

    def __str__(self) -> str:
        # The OPEN Code, never a name, for one rule with Organizer.
        return self.public_code

    def save(self, *args: Any, **kwargs: Any) -> None:
        """Save, without writing the moderation or picture fields on a full
        save.

        A full save of an existing Club writes every loaded field except
        ``CLUB_MODERATION_FIELDS`` (#888) and ``CLUB_PICTURE_FIELDS`` (#885),
        so an instance loaded before a moderator acted, or before the picture
        changed, cannot undo it. A new Club must start with none of them, so
        a copy of a moderated one, or of one with a picture, is refused
        before any code is issued. An explicit ``update_fields`` that names
        one, and the raw writes, set them with no check and no Audit Event:
        only ``apps.clubs.club_moderation`` and ``apps.clubs.club_pictures``
        may.
        """
        if self._state.adding:
            if self.taken_down_at is not None or self.name_locked is True:
                raise ValueError(
                    "A new club starts shown, with its name unlocked: change "
                    "that through apps.clubs.club_moderation."
                )
            if any(getattr(self, name) for name in CLUB_PICTURE_FIELDS):
                raise ValueError(
                    "A new club starts with no picture: set one through "
                    "apps.clubs.club_pictures."
                )
        elif kwargs.get("update_fields") is None:
            deferred = self.get_deferred_fields()
            kwargs["update_fields"] = [
                field.name
                for field in self._meta.concrete_fields
                if not field.primary_key
                and field.attname not in deferred
                and field.name not in (*CLUB_MODERATION_FIELDS, *CLUB_PICTURE_FIELDS)
            ]
        super().save(*args, **kwargs)


class Organizer(_LinkMessagesModel, _CleanedTextModel):
    """A person or a body that runs events (CONTEXT.md, Organizer).

    A person who organizes alone is an Organizer with one OrganizerMember.
    A verified Organizer's submissions count as confirmed once its trial
    has ended (#371, ADR 0064), so change
    ``verified_at`` and ``verified_by`` only through
    ``apps.clubs.services.verify_organizer`` and ``unverify_organizer``. A
    raw write skips the actor checks and the Audit Event.
    """

    public_code_type = CodeType.ORGANIZER
    TEXT_FIELDS: ClassVar[tuple[str, ...]] = ("name",)
    # Not a field. The services set it on the instance they are given at
    # every call: True when that call changed the verified status, so a
    # caller can report exactly what it did.
    verification_changed: bool = False

    name = models.CharField(max_length=200)
    verified_at = models.DateTimeField(null=True, blank=True, editable=False)
    # PROTECT, like the audit log: an Account that has verified is
    # deactivated, not deleted.
    verified_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
        editable=False,
        error_messages=_ACCOUNT_MESSAGES,
    )
    # The trial (#371, ADR 0064): an Organizer is in its trial while it is
    # verified and this is empty. Every verification clears it, so each
    # starts a new trial; only the daily task apps.clubs.trials sets it.
    trial_ended_at = models.DateTimeField(null=True, blank=True, editable=False)
    # The trial's length a moderator gave at verification, in days: at
    # least the shortest trial for the evidence level, which a basic
    # verification always stores (#372). Empty means the
    # ORGANIZER_TRIAL_DAYS setting (a strong verification with no longer
    # trial, or one from before #372).
    trial_days = models.PositiveIntegerField(null=True, blank=True, editable=False)
    # The evidence level the moderator accepted for the current
    # verification (#372, ADR 0064); empty while unverified.
    # The database default keeps an insert that does not name the column
    # (code from before #372, during a deploy) working.
    evidence_level = models.CharField(
        max_length=10,
        choices=EvidenceLevel.choices,
        blank=True,
        editable=False,
        default="",
        db_default="",
        error_messages=_CHOICE_MESSAGES,
    )
    # An admin member's consent to the public listing on openpb.org (#539,
    # ADR 0124). The listing shows only listed Organizers that are verified
    # now (``listed_organizers``). An unverify, and an Account deletion that
    # leaves no admin member, turn it off.
    listed = models.BooleanField(default=False, db_default=False, editable=False)
    # When an admin member closed it (#889, ADR 0054 as amended); empty while
    # it is open. Final: nobody reopens a closed Organizer. It has no name,
    # member, invite, or grant, and gets no verification, member, grant,
    # Event, or Partner Application.
    closed_at = models.DateTimeField(null=True, blank=True, editable=False)

    class Meta:
        permissions = (("verify_organizer", "Can verify or unverify an organizer"),)
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.CheckConstraint(
                condition=~Q(name__regex=r"^\s*$"),
                name="clubs_organizer_name_not_empty",
            ),
            models.CheckConstraint(
                condition=Q(verified_at__isnull=True, verified_by__isnull=True)
                | Q(verified_at__isnull=False, verified_by__isnull=False),
                name="organizer_verified_pair",
            ),
            models.CheckConstraint(
                condition=Q(closed_at__isnull=True) | Q(verified_at__isnull=True),
                name="clubs_organizer_closed_unverified",
            ),
        ]

    def __str__(self) -> str:
        # The OPEN Code, never the name: it may be a person's (ADR 0009).
        return self.public_code

    def save(self, *args: Any, **kwargs: Any) -> None:
        """Save, without writing verification on a full save.

        A full save of an existing Organizer writes every loaded field
        except ``verified_at``, ``verified_by``, the trial fields
        (``trial_ended_at``, ``trial_days``, #371), ``evidence_level``
        (#372), and ``listed`` (#539), so an instance loaded before a
        verify, an unverify, a trial end, or a listing change cannot write
        the old values back. A new Organizer must start unverified and off
        the public listing, so a copy of a verified or listed one is refused
        before any code is issued.

        These still write verification with no actor check and no Audit
        Event, so never use them for it: an explicit ``update_fields``
        that names either field (the services pass one, under a lock),
        ``update_or_create`` with either field in ``defaults`` (it saves
        with those ``update_fields``), and, like any raw write,
        ``QuerySet.update``, ``bulk_update``, and raw SQL. Change
        verification only through ``apps.clubs.services``.

        The same writes set ``listed`` with no consent, age check, or Audit
        Event: an explicit ``update_fields`` that names it,
        ``update_or_create`` with it in ``defaults``, and the raw writes.
        Change it only through ``apps.clubs.self_service.set_listing``;
        ``unverify_organizer`` and Account deletion turn it off.

        ``closed_at`` (#889) is left out of a full save the same way, and
        the same writes set it with no check: only
        ``apps.clubs.self_service.close_organizer`` may. A new Organizer
        must start open. A save of an existing row that writes ``name``
        first locks the stored row (``FOR UPDATE``) and is refused when it
        is closed, so an instance loaded before the close cannot write the
        erased name back.
        """
        if self._state.adding:
            if self.verified_at is not None or self.verified_by_id is not None:
                raise ValueError(
                    "A new organizer starts unverified: verify it through "
                    "apps.clubs.services."
                )
            if self.listed:
                raise ValueError(
                    "A new organizer starts off the public listing: list it "
                    "through apps.clubs.self_service."
                )
            if self.closed_at is not None:
                raise ValueError(
                    "A new organizer starts open: close it through "
                    "apps.clubs.self_service."
                )
            super().save(*args, **kwargs)
            return
        update_fields = kwargs.get("update_fields")
        if update_fields is None:
            deferred = self.get_deferred_fields()
            update_fields = [
                field.name
                for field in self._meta.concrete_fields
                if not field.primary_key
                and field.attname not in deferred
                and field.name not in VERIFICATION_FIELDS
                and field.name not in LISTING_FIELDS
                and field.name not in CLOSE_FIELDS
            ]
        # A one-pass iterator is read once.
        kwargs["update_fields"] = update_fields = tuple(update_fields)
        with transaction.atomic():
            if "name" in update_fields and self._stored_closed():
                raise ValidationError({"name": CLOSED_ORGANIZER_MESSAGE})
            super().save(*args, **kwargs)

    def _stored_closed(self) -> bool:
        """Lock the stored row and return whether it is closed (#889)."""
        return (
            Organizer.objects.select_for_update()
            .filter(pk=self.pk)
            .values_list("closed_at", flat=True)
            .first()
            is not None
        )

    def delete(self, *args: Any, **kwargs: Any) -> tuple[int, dict[str, int]]:
        """Delete an unverified Organizer. A verified one is refused.

        The check reads the stored row under a lock, not this instance.

        Deleting would drop the verification with no Audit Event, so
        unverify it first through the services, which records one.
        ``QuerySet.delete()`` skips this check, like any other raw write.
        """
        with transaction.atomic():
            # Lock and read the stored row: an instance loaded before a
            # verify would otherwise delete a verified Organizer.
            stored = (
                Organizer.objects.select_for_update()
                .filter(pk=self.pk)
                .values_list("verified_at", flat=True)
                .first()
            )
            if self.is_verified or stored is not None:
                raise VerifiedOrganizerDelete([self.public_code])
            return super().delete(*args, **kwargs)

    @property
    def is_verified(self) -> bool:
        return self.verified_at is not None

    @property
    def is_closed(self) -> bool:
        return self.closed_at is not None

    @property
    def in_trial(self) -> bool:
        """True while it is verified and its trial has not ended (#371).

        Reads this instance's values: a permission check reads the stored
        row instead (``apps.matches.services.hold_organizer_trial``, and
        ``apps.matches.permissions.can_confirm_as_organizer``).
        """
        return self.verified_at is not None and self.trial_ended_at is None


def hold_open_organizer(organizer_id: int) -> bool:
    """Hold the Organizer row ``FOR KEY SHARE`` until the transaction ends,
    and return whether it exists and is open (#889).

    Call it in the transaction that makes a row naming the Organizer. A
    close holds the row ``FOR UPDATE``, so one that came first is waited for
    and then read, and one that comes after waits and sees the new row.
    ``FOR KEY SHARE`` conflicts only with ``FOR UPDATE``. Django has no
    share modes, so this is raw SQL, as in ``apps.accounts.locks``.
    """
    table = connection.ops.quote_name(Organizer._meta.db_table)
    with connection.cursor() as cursor:
        cursor.execute(
            f"SELECT closed_at IS NULL FROM {table} WHERE id = %s FOR KEY SHARE",  # noqa: S608 - table name from the model, value is a parameter
            [organizer_id],
        )
        row = cursor.fetchone()
    return row is not None and bool(row[0])


def _named_organizer_id(row: models.Model) -> int | None:
    """The id of the Organizer ``row.organizer`` names, or None when it
    names none or the id is of the wrong type (field validation reports
    both)."""
    field = row._meta.get_field("organizer")
    assert isinstance(field, models.ForeignKey)  # noqa: S101 - for mypy: the caller's own foreign key
    try:
        organizer_id = field.to_python(getattr(row, field.attname))
    except ValidationError:
        return None
    return None if organizer_id is None else int(organizer_id)


def names_closed_organizer(row: models.Model) -> bool:
    """Whether ``row.organizer`` is closed now (#889), read without a lock:
    for a form's message in ``clean()``, or under the caller's own lock."""
    organizer_id = _named_organizer_id(row)
    return (
        organizer_id is not None
        and Organizer.objects.filter(pk=organizer_id, closed_at__isnull=False).exists()
    )


def refuse_closed_organizer(
    row: models.Model,
    update_fields: Collection[str] | None = None,
    *,
    stored_organizer_id: int | None = None,
) -> None:
    """Refuse a save that would make ``row`` name a closed Organizer (#889).

    Call it in the save's transaction, with the save's ``update_fields``.
    It holds the Organizer (``hold_open_organizer``) only when the save
    writes ``organizer`` and the row is new or its stored Organizer
    differs: a close locks the Organizer before the rows that name it, so
    a save that already holds an unchanged row must not wait for it. A
    caller that read the stored Organizer under the row's lock passes it as
    ``stored_organizer_id``; otherwise it is read here.

    ``ValidationError`` on ``organizer`` when it is closed. ``ValueError``
    with fixed text when it no longer exists (deleted after the row was
    checked), which is no fault of the submitted value.
    """
    if update_fields is not None and not {"organizer", "organizer_id"}.intersection(
        update_fields
    ):
        return
    organizer_id = _named_organizer_id(row)
    if organizer_id is None or organizer_id == stored_organizer_id:
        return
    if (
        stored_organizer_id is None
        and not row._state.adding
        and type(row)
        ._base_manager.filter(pk=row.pk, organizer_id=organizer_id)
        .exists()
    ):
        return
    if hold_open_organizer(organizer_id):
        return
    if names_closed_organizer(row):
        raise ValidationError({"organizer": CLOSED_ORGANIZER_MESSAGE})
    raise ValueError(MISSING_ORGANIZER_MESSAGE)


def listed_organizers() -> "models.QuerySet[Organizer]":
    """The Organizers on the public listing (#539, ADR 0124).

    Only those an admin listed that are verified now, in a neutral order:
    the name in lower case, then the OPEN Code. Nothing about match
    volume, evidence, or the trial changes the order.
    """
    return Organizer.objects.filter(listed=True, verified_at__isnull=False).order_by(
        Lower("name"), "public_code"
    )


class OrganizerMember(_LinkMessagesModel, AuditedAccessModel):
    """An Account that acts for an Organizer, with its role.

    Change it only through ``apps.audit.access`` (the admin does), which
    records each add, change, and removal. While the Organizer is
    verified, the Account that verified it cannot be its member, so no
    one verifies an Organizer they act for.
    ``clean()`` and ``save()`` refuse it, and any member of a closed
    Organizer (#889). ``bulk_create`` and
    ``QuerySet.update`` skip the check, like any other raw write.
    """

    organizer = models.ForeignKey(
        Organizer,
        on_delete=models.CASCADE,
        related_name="members",
        error_messages=_ORGANIZER_MESSAGES,
    )
    # PROTECT: the membership may be the only link from an Organizer that
    # is a person to that person, so an Account is not hard-deleted out
    # from under it (ADR 0009, Retention). Account deletion removes it first (ADR 0048).
    account = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="organizer_memberships",
        error_messages=_ACCOUNT_MESSAGES,
    )
    role = models.CharField(
        max_length=16, choices=MemberRole, error_messages=_CHOICE_MESSAGES
    )
    # The New Member Hold (#232, ADR 0057): until this time the member has
    # no Organizer authority and no admin authority (``not_held``). Set
    # when an invite to a verified Organizer is accepted; empty otherwise.
    hold_ends_at = models.DateTimeField(null=True, blank=True)

    AUDIT_ADD = AuditAction.ORGANIZER_MEMBER_ADD
    AUDIT_CHANGE = AuditAction.ORGANIZER_MEMBER_CHANGE
    AUDIT_REMOVE = AuditAction.ORGANIZER_MEMBER_REMOVE
    AUDIT_RELATED = ("organizer",)
    # save() locks the Organizer first, and so does the Organizer's delete.
    AUDIT_LOCK_FIRST = ("organizer",)
    AUDIT_LOCK_STORED = True

    class Meta:
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["organizer", "account"],
                name="clubs_organizermember_unique_pair",
            ),
            models.CheckConstraint(
                condition=Q(role__in=MemberRole.values),
                name="clubs_organizermember_role_valid",
            ),
        ]

    def __str__(self) -> str:
        # Never the Account's email (CLAUDE.md, Personal data).
        return f"{self.organizer.public_code} {self.role}"

    def save(self, *args: Any, **kwargs: Any) -> None:
        """Save, refusing the Organizer's verifier as a member, and any
        member of a closed Organizer (#889).

        The Organizer row is locked first, as the services lock it, so a
        verify or a close and this save run in turn and the rules hold
        either way.
        """
        with transaction.atomic():
            if self._account_verified_organizer(lock=True):
                raise ValidationError({"account": _VERIFIER_MEMBER})
            if names_closed_organizer(self):
                raise ValidationError({"organizer": CLOSED_ORGANIZER_MESSAGE})
            super().save(*args, **kwargs)

    def clean(self) -> None:
        if self._account_verified_organizer(lock=False):
            raise ValidationError({"account": _VERIFIER_MEMBER})
        if names_closed_organizer(self):
            raise ValidationError({"organizer": CLOSED_ORGANIZER_MESSAGE})
        if (
            self.role == MemberRole.ADMIN
            and self.account_id is not None
            and admin_rule_applies(self, self.account_id, self.role)
            and admin_account_refused(self.account_id)
        ):
            raise ValidationError({"account": ADMIN_ACCOUNT_MESSAGE})

    def audit_values(self) -> dict[str, Any]:
        # The Account's row id, never its email; the Organizer's OPEN Code,
        # never its name (ADR 0009). The hold's end only when set, so an
        # unheld member's events keep their shape.
        values: dict[str, Any] = {
            "organizer": self.organizer.public_code,
            "account": self.account_id,
            "role": self.role,
        }
        if self.hold_ends_at is not None:
            values["hold_ends_at"] = self.hold_ends_at.isoformat()
        return values

    @classmethod
    def access_changed(
        cls, before: Self | None, after: Self | None, *, actor: Actor
    ) -> None:
        """Suspend the applications the Organizer owns that an admin who
        stopped being one registered (ADR 0185), and keep a removed
        Account from its open invites (ADR 0186)."""
        # Imported here: apps.partners imports this module.
        from apps.partners.approval import suspend_for_former_admin

        if before is None:
            return
        left = (
            after is None
            or after.account_id != before.account_id
            or after.organizer_id != before.organizer_id
        )
        if before.role == MemberRole.ADMIN and (
            left or (after is not None and after.role != MemberRole.ADMIN)
        ):
            suspend_for_former_admin(
                before.organizer_id, before.account_id, actor=actor
            )
        if left:
            refuse_account(
                OrganizerInvite.objects.filter(organizer_id=before.organizer_id),
                before.account_id,
            )

    def access_notice(
        self,
        change: AccessChange,
        *,
        actor: Actor,
        before: dict[str, Any] | None,
        after: dict[str, Any] | None,
    ) -> None:
        """Tell the Organizer's other admins (#232). A change of the hold
        alone sends nothing; a move to another Account reads as a removal
        of the old Account, which is told when it was an admin, then an
        add of the new one."""
        from apps.clubs.notices import (
            ORGANIZER,
            NoticeKind,
            SecurityNotice,
            account_ids,
            schedule_notice,
            subject_told,
        )

        kind = {
            "add": NoticeKind.MEMBER_ADDED,
            "remove": NoticeKind.MEMBER_REMOVED,
        }.get(change)
        if change == "change" and before is not None and after is not None:
            if before["account"] != after["account"]:
                kind = NoticeKind.MEMBER_ADDED
            elif before["role"] != after["role"]:
                kind = NoticeKind.MEMBER_ROLE_CHANGED
        if kind is None:
            return
        subjects = [values["account"] for values in (before, after) if values]
        told: frozenset[int] = frozenset()
        # A removed or demoted admin, or an admin row moved off its
        # Account, is told too: it is no admin at commit.
        if (
            before is not None
            and before["role"] == MemberRole.ADMIN
            and (
                after is None
                or after["role"] != MemberRole.ADMIN
                or before["account"] != after["account"]
            )
        ):
            told = subject_told(actor, before["account"])
        exclude = account_ids(actor, *subjects)
        if (
            before is not None
            and after is not None
            and before["account"] != after["account"]
        ):
            schedule_notice(
                SecurityNotice(
                    kind=NoticeKind.MEMBER_REMOVED,
                    scope=ORGANIZER,
                    scope_id=self.organizer_id,
                    code=self.organizer.public_code,
                    exclude=exclude,
                    told=told,
                )
            )
            told = frozenset()
        schedule_notice(
            SecurityNotice(
                kind=kind,
                scope=ORGANIZER,
                scope_id=self.organizer_id,
                code=self.organizer.public_code,
                role=self.role,
                hold_ends_at=(
                    self.hold_ends_at if kind == NoticeKind.MEMBER_ADDED else None
                ),
                exclude=exclude,
                told=told,
            )
        )

    def _account_verified_organizer(self, *, lock: bool) -> bool:
        """True when ``account`` is the Organizer's ``verified_by``."""
        if self.organizer_id is None or self.account_id is None:
            # Field validation reports a missing link.
            return False
        organizer_field = self._meta.get_field("organizer")
        account_field = self._meta.get_field("account")
        assert isinstance(organizer_field, models.ForeignKey)  # noqa: S101 - for mypy: the model's own foreign key
        assert isinstance(account_field, models.ForeignKey)  # noqa: S101 - for mypy: the model's own foreign key
        try:
            organizer_id = organizer_field.to_python(self.organizer_id)
            account_id = account_field.to_python(self.account_id)
        except ValidationError:
            # An id of the wrong type: field validation reports it.
            return False
        organizers = Organizer.objects.filter(pk=organizer_id)
        if lock:
            organizers = organizers.select_for_update()
        verified_by = organizers.values_list("verified_by_id", flat=True).first()
        return verified_by is not None and verified_by == account_id


class ClubRole(_LinkMessagesModel, AuditedAccessModel):
    """An Account's role at a Club.

    A Club admin manages the Club's profile, its Club Organizer Grants, and
    its Club Application Grants (#556).
    A Club Role gives no authority to submit or change a match (ADR 0021).
    Change it only through ``apps.audit.access`` (the admin and
    ``apps.clubs.club_self_service`` do), which records each add, change,
    and removal.
    """

    club = models.ForeignKey(
        Club,
        on_delete=models.CASCADE,
        related_name="roles",
        error_messages=_CLUB_MESSAGES,
    )
    account = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="club_roles",
        error_messages=_ACCOUNT_MESSAGES,
    )
    role = models.CharField(
        max_length=16, choices=ClubRoleKind, error_messages=_CHOICE_MESSAGES
    )

    AUDIT_ADD = AuditAction.CLUB_ROLE_ADD
    AUDIT_CHANGE = AuditAction.CLUB_ROLE_CHANGE
    AUDIT_REMOVE = AuditAction.CLUB_ROLE_REMOVE
    AUDIT_RELATED = ("club",)

    class Meta:
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["club", "account"],
                name="clubs_clubrole_unique_pair",
            ),
            models.CheckConstraint(
                condition=Q(role__in=ClubRoleKind.values),
                name="clubs_clubrole_role_valid",
            ),
        ]

    def __str__(self) -> str:
        # Never the Account's email (CLAUDE.md, Personal data).
        return f"{self.club.public_code} {self.role}"

    def clean(self) -> None:
        if (
            self.role == ClubRoleKind.ADMIN
            and self.account_id is not None
            and admin_rule_applies(self, self.account_id, self.role)
            and admin_account_refused(self.account_id)
        ):
            raise ValidationError({"account": ADMIN_ACCOUNT_MESSAGE})

    def audit_values(self) -> dict[str, Any]:
        # The Account's row id, never its email (ADR 0009).
        return {
            "club": self.club.public_code,
            "account": self.account_id,
            "role": self.role,
        }

    @classmethod
    def access_changed(
        cls, before: Self | None, after: Self | None, *, actor: Actor
    ) -> None:
        """Keep a removed Account from the Club's open invites (ADR
        0186)."""
        if before is not None and (
            after is None
            or after.account_id != before.account_id
            or after.club_id != before.club_id
        ):
            refuse_account(
                ClubInvite.objects.filter(club_id=before.club_id), before.account_id
            )

    def access_notice(
        self,
        change: AccessChange,
        *,
        actor: Actor,
        before: dict[str, Any] | None,
        after: dict[str, Any] | None,
    ) -> None:
        """Tell the Club's other admins (#232). A move to another Account
        reads as a removal of the old Account, which is told, then an add
        of the new one."""
        from apps.clubs.notices import (
            CLUB,
            NoticeKind,
            SecurityNotice,
            account_ids,
            schedule_notice,
            subject_told,
        )

        if change == "remove":
            kind = NoticeKind.CLUB_ADMIN_REMOVED
        elif change == "add" or (
            before is not None
            and after is not None
            and before["account"] != after["account"]
        ):
            kind = NoticeKind.CLUB_ADMIN_ADDED
        else:
            return
        subjects = [values["account"] for values in (before, after) if values]
        # A removed admin, or one whose row moved to another Account, is
        # told too: it is no admin at commit.
        told = (
            subject_told(actor, before["account"])
            if before is not None
            else frozenset()
        )
        exclude = account_ids(actor, *subjects)
        if change == "change":
            # A move: the old Account lost the role first.
            schedule_notice(
                SecurityNotice(
                    kind=NoticeKind.CLUB_ADMIN_REMOVED,
                    scope=CLUB,
                    scope_id=self.club_id,
                    code=self.club.public_code,
                    exclude=exclude,
                    told=told,
                )
            )
            told = frozenset()
        schedule_notice(
            SecurityNotice(
                kind=kind,
                scope=CLUB,
                scope_id=self.club_id,
                code=self.club.public_code,
                exclude=exclude,
                told=told,
            )
        )


class ClubOrganizerGrant(_LinkMessagesModel, AuditedAccessModel):
    """A Club's consent for one Organizer to name it (ADR 0021).

    ``apps.matches.permissions`` and ``Event.clean()`` use it: a match or
    an Event that names a Club needs a grant from that Club to the
    Event's Organizer. The grant gives consent, not trust: the Organizer
    must still be verified. Change it only through ``apps.audit.access``
    (the admin and ``apps.clubs.club_self_service`` do), which records
    each add, change, and removal.
    """

    club = models.ForeignKey(
        Club,
        on_delete=models.CASCADE,
        related_name="organizer_grants",
        error_messages=_CLUB_MESSAGES,
    )
    organizer = models.ForeignKey(
        Organizer,
        on_delete=models.CASCADE,
        related_name="club_grants",
        error_messages=_ORGANIZER_MESSAGES,
    )
    created_at = models.DateTimeField(auto_now_add=True)

    AUDIT_ADD = AuditAction.CLUB_ORGANIZER_GRANT_ADD
    AUDIT_CHANGE = AuditAction.CLUB_ORGANIZER_GRANT_CHANGE
    AUDIT_REMOVE = AuditAction.CLUB_ORGANIZER_GRANT_REMOVE
    AUDIT_RELATED = ("club", "organizer")

    class Meta:
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["club", "organizer"],
                name="clubs_cluborganizergrant_unique_pair",
            ),
        ]

    def __str__(self) -> str:
        # Codes, never a name (CLAUDE.md, Personal data).
        return f"{self.club.public_code} {self.organizer.public_code}"

    def save(self, *args: Any, **kwargs: Any) -> None:
        """Save, refusing a grant to a closed Organizer (#889)."""
        update_fields = kwargs.get("update_fields")
        if update_fields is not None:
            # Read a one-pass iterator once, and hand Django the same values.
            update_fields = tuple(update_fields)
            kwargs["update_fields"] = update_fields
        with transaction.atomic():
            refuse_closed_organizer(self, update_fields)
            super().save(*args, **kwargs)

    def clean(self) -> None:
        super().clean()
        if names_closed_organizer(self):
            raise ValidationError({"organizer": CLOSED_ORGANIZER_MESSAGE})

    def audit_values(self) -> dict[str, Any]:
        # OPEN Codes, never a name (ADR 0009).
        return {
            "club": self.club.public_code,
            "organizer": self.organizer.public_code,
        }

    def access_notice(
        self,
        change: AccessChange,
        *,
        actor: Actor,
        before: dict[str, Any] | None,
        after: dict[str, Any] | None,
    ) -> None:
        """Tell the Club's admins, but the actor (#232). A row moved to
        another Club or Organizer reads as a removal from the stored side
        and an add on the new one."""
        from apps.clubs.notices import (
            CLUB,
            NoticeKind,
            SecurityNotice,
            account_ids,
            schedule_notice,
        )

        if change == "change" and before is not None:
            old_club = (
                Club.objects.filter(public_code=before["club"])
                .values_list("pk", flat=True)
                .first()
            )
            if old_club is not None:
                schedule_notice(
                    SecurityNotice(
                        kind=NoticeKind.CLUB_GRANT_REMOVED,
                        scope=CLUB,
                        scope_id=old_club,
                        code=before["club"],
                        organizer_code=before["organizer"],
                        exclude=account_ids(actor),
                    )
                )
        kind = (
            NoticeKind.CLUB_GRANT_REMOVED
            if change == "remove"
            else NoticeKind.CLUB_GRANT_ADDED
        )
        schedule_notice(
            SecurityNotice(
                kind=kind,
                scope=CLUB,
                scope_id=self.club_id,
                code=self.club.public_code,
                organizer_code=self.organizer.public_code,
                exclude=account_ids(actor),
            )
        )


class OrganizerReportReason(models.TextChoices):
    """Why an Account reports an Organizer to OPEN Moderators (#271).

    No free text: a report holds one of these and nothing the reporter
    wrote.
    """

    WRONG_RESULTS = "wrong_results", "Posts wrong results"
    FAKE_MATCHES = "fake_matches", "Records matches that were not played"
    IGNORES_DISPUTES = "ignores_disputes", "Ignores disputes"
    MISUSES_PLAYER_DATA = "misuses_player_data", "Misuses player data"
    OTHER = "other", "Other"


class OrganizerReport(_LinkMessagesModel):
    """An Account's report of a verified Organizer to OPEN Moderators (#271).

    Create and close it only through ``apps.clubs.reports``, which checks
    the actor and records an Audit Event. A report is open while
    ``closed_at`` is empty; an Account has at most one open report per
    Organizer (a partial unique constraint). A report changes nothing
    else: no Match, flag, rating, or Organizer field.

    The reporter is held here and in the Audit Event's actor only. No API
    response, email, or Organizer member sees it; the admin shows it to
    moderators as the reporter's Player's OPEN Code.
    """

    organizer = models.ForeignKey(
        Organizer,
        on_delete=models.PROTECT,
        related_name="reports",
        error_messages=_ORGANIZER_MESSAGES,
    )
    # CASCADE: the row follows the Account's retention (ADR 0009). The
    # Audit Event's actor (PROTECT) keeps the Account row while it exists.
    reporter = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="+",
        error_messages=_ACCOUNT_MESSAGES,
    )
    reason = models.CharField(
        max_length=32,
        choices=OrganizerReportReason,
        error_messages=_CHOICE_MESSAGES,
    )
    created_at = models.DateTimeField(auto_now_add=True)
    closed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        default_permissions = ("view",)
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["organizer", "reporter"],
                condition=Q(closed_at__isnull=True),
                name="clubs_one_open_report_per_account",
                violation_error_message=(
                    "This account already has an open report on this organizer."
                ),
            ),
            models.CheckConstraint(
                condition=Q(reason__in=OrganizerReportReason.values),
                name="clubs_organizerreport_reason_valid",
            ),
        ]

    def __str__(self) -> str:
        # The row id only. Django lists cascaded rows by this text (the
        # Account admin's delete page), so it never names the Organizer the
        # Account reported, or the reporter.
        return f"Organizer report {self.pk}"

    @property
    def is_open(self) -> bool:
        return self.closed_at is None


class ClubReportReason(models.TextChoices):
    """Why an Account reports a Club to OPEN Moderators (#888).

    No free text: a report holds one of these and nothing the reporter
    wrote.
    """

    PRETENDS_TO_BE_ANOTHER_CLUB = (
        "pretends_to_be_another_club",
        "Pretends to be another club",
    )
    DUPLICATE = "duplicate", "Same club as another one on OPEN"
    OFFENSIVE_NAME = "offensive_name", "Has an offensive name"
    NOT_A_REAL_CLUB = "not_a_real_club", "Is not a real club"
    OTHER = "other", "Other"


class ClubReport(_LinkMessagesModel):
    """An Account's report of a Club to OPEN Moderators (#888, ADR 0171).

    Create and close it only through ``apps.clubs.club_reports``, which
    checks the actor and records an Audit Event. A report is open while
    ``closed_at`` is empty; an Account has at most one open report per
    Club (a partial unique constraint). A report changes nothing else.

    The reporter is held here and in the Audit Event's actor only. No API
    response, email, or Club admin sees it, or that a report exists; the
    admin shows it to moderators as the reporter's Player's OPEN Code.
    """

    club = models.ForeignKey(
        Club,
        on_delete=models.PROTECT,
        related_name="reports",
        error_messages=_CLUB_MESSAGES,
    )
    # CASCADE: as OrganizerReport.reporter.
    reporter = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="+",
        error_messages=_ACCOUNT_MESSAGES,
    )
    reason = models.CharField(
        max_length=32,
        choices=ClubReportReason,
        error_messages=_CHOICE_MESSAGES,
    )
    created_at = models.DateTimeField(auto_now_add=True)
    closed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        default_permissions = ("view",)
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["club", "reporter"],
                condition=Q(closed_at__isnull=True),
                name="clubs_one_open_club_report_per_account",
                violation_error_message=(
                    "This account already has an open report on this club."
                ),
            ),
            models.CheckConstraint(
                condition=Q(reason__in=ClubReportReason.values),
                name="clubs_clubreport_reason_valid",
            ),
        ]

    def __str__(self) -> str:
        # The row id only, as OrganizerReport: the Account admin's delete
        # page lists it.
        return f"Club report {self.pk}"

    @property
    def is_open(self) -> bool:
        return self.closed_at is None


class ClubPictureReportReason(models.TextChoices):
    """Why an Account reports a Club's picture to OPEN Moderators (#885).

    No free text: a report holds one of these and nothing the reporter
    wrote. ``SHOWS_A_PERSON`` is how somebody in a photo asks for its
    removal.
    """

    SEXUAL_CONTENT = "sexual_content", "Sexual content"
    VIOLENCE_OR_HATE = "violence_or_hate", "Violence or hate"
    NOT_THIS_CLUB = "not_this_club", "Not a picture of this club"
    SHOWS_A_PERSON = "shows_a_person", "Shows a person who should not be in it"
    OTHER = "other", "Other"


class ClubPictureReport(_LinkMessagesModel):
    """An Account's report of a Club's picture to OPEN Moderators (#885,
    ADR 0172).

    Create and close it only through ``apps.clubs.club_picture_reports`` and
    ``apps.clubs.club_pictures``, which check the actor and record an Audit
    Event. A report is open while ``closed_at`` is empty; an Account has at
    most one open report per Club (a partial unique constraint). It stores
    the version of the picture it was about, never the picture or its key.
    Replacing or removing the picture leaves open reports open; a
    moderator's removal or block closes every open one on the Club.

    The reporter is held here and in the Audit Event's actor only. No API
    response, email, or Club admin sees it, or that a report exists; the
    admin shows it to moderators as the reporter's Player's OPEN Code.
    """

    club = models.ForeignKey(
        Club,
        on_delete=models.PROTECT,
        related_name="picture_reports",
        error_messages=_CLUB_MESSAGES,
    )
    # CASCADE: as OrganizerReport.reporter.
    reporter = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="+",
        error_messages=_ACCOUNT_MESSAGES,
    )
    reason = models.CharField(
        max_length=32,
        choices=ClubPictureReportReason,
        error_messages=_CHOICE_MESSAGES,
    )
    picture_version = models.CharField(max_length=32)
    created_at = models.DateTimeField(auto_now_add=True)
    closed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        default_permissions = ("view",)
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["club", "reporter"],
                condition=Q(closed_at__isnull=True),
                name="clubs_one_open_picture_report_per_account",
                violation_error_message=(
                    "This account already has an open report on this picture."
                ),
            ),
            models.CheckConstraint(
                condition=Q(reason__in=ClubPictureReportReason.values),
                name="clubs_clubpicturereport_reason_valid",
            ),
        ]

    def __str__(self) -> str:
        # The row id only, as OrganizerReport: the Account admin's delete
        # page lists it.
        return f"Club picture report {self.pk}"

    @property
    def is_open(self) -> bool:
        return self.closed_at is None


class OrganizerInvite(_LinkMessagesModel, InviteModel):
    """An admin member's invite of an address to act for an Organizer (#229).

    Create, accept, and delete it only through ``apps.clubs.self_service``.
    One invite per Organizer and address: inviting the address again
    replaces it. The address is an identifying field, so no admin, API
    response, Audit Event, or log line shows it; the row is deleted when
    accepted or canceled by an admin (ADR 0186), when it expires
    (``sweep_organizer_invites``), when its sender is demoted or removed through self-service, when its Organizer
    is closed (#889), and at Account deletion.
    """

    organizer = models.ForeignKey(
        Organizer,
        on_delete=models.CASCADE,
        related_name="invites",
        error_messages=_ORGANIZER_MESSAGES,
    )
    role = models.CharField(
        max_length=16, choices=MemberRole, error_messages=_CHOICE_MESSAGES
    )

    class Meta:
        # No admin: the row holds an address.
        default_permissions = ()
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["organizer", "email"],
                name="clubs_organizerinvite_unique_address",
            ),
            models.CheckConstraint(
                condition=Q(role__in=MemberRole.values),
                name="clubs_organizerinvite_role_valid",
            ),
        ]

    def __str__(self) -> str:
        # The row id only: never the address or the Organizer's name.
        return f"Organizer invite {self.pk}"


class OrganizerVerificationRequest(_LinkMessagesModel):
    """An admin member's request that moderators verify an Organizer (#229).

    Create it only through ``apps.clubs.self_service.request_verification``
    and close it only through ``apps.clubs.verification_requests``: a
    verify closes it, a moderator closes it with a reason, an admin member
    withdraws it (#687,
    ``apps.clubs.self_service.withdraw_verification_request``), or the
    daily task closes it when a Moderator Question went unanswered (#394,
    ``apps.clubs.verification_questions``). An admin member changes the
    form only to answer a Moderator Question
    (``apps.clubs.self_service.update_verification_request``). A request
    changes nothing about verification. One open request per Organizer
    (a partial unique constraint).

    The structured form (#372, ADR 0064) is the evidence a moderator
    verifies on, shown to moderators in the admin and, while the request
    is open, to the Organizer's admin members with MFA through the API
    (#470, ADR 0102; never ``statement``, ``listing_results``, or
    ``accepted_evidence_level``): a website, public
    event listings, expected volume, how the Organizer will submit, the
    Clubs it runs events for, a note, and two attestations. A close of the
    Organizer (#889), and the Account deletion of its only member, blank
    the free-text fields with the Organizer's name.
    ``statement`` is the old free-text form (ADR 0054), kept read-only on
    closed old requests. The check fields hold the automated checks
    (#373, ``apps.clubs.verification_checks``), which only its task
    writes; ``request_verification`` sets ``domain_token``, and the update
    resets the check fields when the website or event links change.
    ``accepted_evidence_level`` is the level the verify that closed it
    accepted.
    """

    organizer = models.ForeignKey(
        Organizer,
        on_delete=models.PROTECT,
        related_name="verification_requests",
        error_messages=_ORGANIZER_MESSAGES,
    )
    # The old form's text (ADR 0054). The new form has none; kept on old
    # closed requests for moderators, blanked with the other free text.
    statement = models.TextField(blank=True)
    # The structured form (#372). Every request made since has at least
    # one event link and both attestations (request_verification).
    website = models.URLField(max_length=2000, blank=True)
    event_links = models.JSONField(default=list, blank=True)
    events_per_month = models.PositiveIntegerField(null=True, blank=True)
    matches_per_month = models.PositiveIntegerField(null=True, blank=True)
    submission_method = models.CharField(
        max_length=20,
        choices=SubmissionMethod.choices,
        blank=True,
        error_messages=_CHOICE_MESSAGES,
    )
    platform_name = models.CharField(max_length=100, blank=True)
    # The canonical OPEN Codes of the Clubs the Organizer says it runs
    # events for. Codes, not links: a Club delete keeps them (a code is
    # never issued again, ADR 0008). Only a current ClubOrganizerGrant
    # from one of them counts as evidence.
    club_codes = models.JSONField(default=list, blank=True)
    note = models.TextField(blank=True)
    attests_honest_results = models.BooleanField(default=False)
    attests_void_and_unverify = models.BooleanField(default=False)
    # The automated checks (#373). request_verification sets domain_token
    # (migration 0013 filled it on open requests made before); every other
    # check field is written only by
    # apps.clubs.verification_checks.run_verification_checks.
    domain_token = models.CharField(max_length=100, blank=True)
    domain_check = models.CharField(
        max_length=10,
        choices=CheckState.choices,
        default=CheckState.NOT_RUN,
        error_messages=_CHOICE_MESSAGES,
    )
    domain_checked_at = models.DateTimeField(null=True, blank=True)
    listing_check = models.CharField(
        max_length=10,
        choices=CheckState.choices,
        default=CheckState.NOT_RUN,
        error_messages=_CHOICE_MESSAGES,
    )
    listings_checked_at = models.DateTimeField(null=True, blank=True)
    # Per link results with fixed keys (position, result, reason, status,
    # on_domain, redirect_host), never page content.
    listing_results = models.JSONField(default=list, blank=True)
    # The level the verify that closed it accepted (rule ``verified``).
    accepted_evidence_level = models.CharField(
        max_length=10,
        choices=EvidenceLevel.choices,
        blank=True,
        error_messages=_CHOICE_MESSAGES,
    )
    created_at = models.DateTimeField(auto_now_add=True)
    closed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        default_permissions = ("view",)
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["organizer"],
                condition=Q(closed_at__isnull=True),
                name="clubs_one_open_verification_request",
                violation_error_message=(
                    "This organizer already has an open verification request."
                ),
            ),
        ]

    def __str__(self) -> str:
        # The row id only: Django lists protected rows by this text.
        return f"Organizer verification request {self.pk}"

    @property
    def is_open(self) -> bool:
        return self.closed_at is None


_REQUEST_MESSAGES = {"invalid": "Choose an existing verification request."}


class OrganizerVerificationQuestion(_LinkMessagesModel):
    """A moderator's question to an Organizer about its open Verification
    Request (#394, ADR 0064 as amended): a Moderator Question.

    Ask it only through ``apps.clubs.verification_questions.ask_question``,
    which checks the moderator and records an Audit Event. An admin member
    answers it only by updating the request's form
    (``apps.clubs.self_service.update_verification_request``), which sets
    ``answered_at``. One unanswered question per request (a partial unique
    constraint). A request whose question stays unanswered for
    ``ORGANIZER_VERIFICATION_REQUEST_DAYS`` closes (rule ``unanswered``).

    ``note`` is free text a moderator wrote; it may name a person. Only
    moderators and the Organizer's admin members read it, never in an
    Audit Event, an email, or a log line. A close of the Organizer (#889)
    and Account deletion blank it with the request's free text.
    """

    request = models.ForeignKey(
        OrganizerVerificationRequest,
        on_delete=models.CASCADE,
        related_name="questions",
        error_messages=_REQUEST_MESSAGES,
    )
    # Blank only so a close of the Organizer or Account deletion can blank
    # it: ask_question refuses a blank note.
    note = models.TextField(blank=True)
    asked_at = models.DateTimeField(auto_now_add=True)
    answered_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        default_permissions = ("view",)
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["request"],
                condition=Q(answered_at__isnull=True),
                name="clubs_one_open_question_per_request",
                violation_error_message=(
                    "This verification request already has an open question."
                ),
            ),
        ]

    def __str__(self) -> str:
        # The row id only: never the note or the Organizer.
        return f"Moderator question {self.pk}"

    @property
    def is_open(self) -> bool:
        return self.answered_at is None


class RereviewTrigger(models.TextChoices):
    """Why a verified Organizer went back into review (#394)."""

    ADMIN_ADDED = "admin_added", "An admin member was added"
    UNUSUAL_FLAGS = "unusual_flags", "Unusual submission flags passed the threshold"


class OrganizerRereview(_LinkMessagesModel):
    """A verified Organizer back in the moderators' review queue (#394,
    ADR 0064 as amended): a Re-review.

    Open it only through ``apps.clubs.rereviews`` (an admin member added
    through self-service, or the flag count), and close it only
    there: a moderator clears it with a reason, or an unverify closes it.
    At most one open re-review per Organizer (a partial unique
    constraint). A re-review changes nothing else: no Organizer, Match,
    flag, or rating field, and no authority.
    """

    organizer = models.ForeignKey(
        Organizer,
        on_delete=models.PROTECT,
        related_name="rereviews",
        error_messages=_ORGANIZER_MESSAGES,
    )
    trigger = models.CharField(
        max_length=20, choices=RereviewTrigger, error_messages=_CHOICE_MESSAGES
    )
    # How many signal flags the flag check counted when they reached the
    # threshold: as it opened this, or later on one an added admin opened.
    flag_count = models.PositiveIntegerField(null=True, blank=True)
    opened_at = models.DateTimeField(auto_now_add=True)
    # When OPEN queued the moderators' first emails about it (#977, ADR
    # 0184). Empty: not yet. Only apps.clubs.review_emails sets it.
    moderators_told_at = models.DateTimeField(null=True, blank=True)
    # When OPEN told them of the flags on one an added admin opened: the
    # same time when the first emails named both causes, else later. Always
    # empty for unusual_flags. Set there too.
    flags_told_at = models.DateTimeField(null=True, blank=True)
    closed_at = models.DateTimeField(null=True, blank=True)
    # moderator or organizer_unverified; empty while open.
    close_rule = models.CharField(max_length=32, blank=True)

    class Meta:
        default_permissions = ("view",)
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["organizer"],
                condition=Q(closed_at__isnull=True),
                name="clubs_one_open_rereview_per_organizer",
                violation_error_message=(
                    "This organizer already has an open re-review."
                ),
            ),
            models.CheckConstraint(
                condition=Q(trigger__in=RereviewTrigger.values),
                name="clubs_organizerrereview_trigger_valid",
            ),
        ]

    def __str__(self) -> str:
        # The row id only: Django lists protected rows by this text.
        return f"Organizer re-review {self.pk}"

    @property
    def is_open(self) -> bool:
        return self.closed_at is None


class ClubInvite(_LinkMessagesModel, InviteModel):
    """A Club admin's invite of an address to be a Club admin (#230).

    Create, accept, and delete it only through
    ``apps.clubs.club_self_service``. It gives the admin role, the only
    Club Role. One invite per Club and address: inviting the address
    again replaces it. The address is an identifying field, so no admin,
    API response, Audit Event, or log line shows it; the row is deleted
    when accepted or canceled by an admin (ADR 0186), when it expires
    (``sweep_club_invites``), when its sender is removed through self-service, and at Account deletion.
    """

    club = models.ForeignKey(
        Club,
        on_delete=models.CASCADE,
        related_name="invites",
        error_messages=_CLUB_MESSAGES,
    )

    class Meta:
        # No admin: the row holds an address.
        default_permissions = ()
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["club", "email"],
                name="clubs_clubinvite_unique_address",
            ),
        ]

    def __str__(self) -> str:
        # The row id only: never the address or the Club's name.
        return f"Club invite {self.pk}"
