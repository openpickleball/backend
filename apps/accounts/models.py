from functools import partial
from typing import Any, ClassVar

from django.apps import apps
from django.conf import settings
from django.contrib.auth.hashers import check_password
from django.contrib.auth.models import AbstractUser, BaseUserManager
from django.db import models, transaction
from django.db.models import Q, QuerySet, Value
from django.db.models.functions import Lower
from django.utils import timezone

from apps.accounts.validators import (
    ASCII_EMAIL_MESSAGE,
    EMAIL_MAX_LENGTH,
    is_encodable_password,
    normalize_email_address,
    normalized_email_errors,
    validate_normalized_email,
)


class UserManager(BaseUserManager["User"]):
    """Manager for `User`, keyed on a lowercased email address."""

    use_in_migrations = True

    @classmethod
    def normalize_email(cls, email: str | None) -> str:
        """NFKC-normalize, strip, and lowercase per character (see validators)."""
        return normalize_email_address(email)

    def _create_user(
        self, email: str | None, password: str | None, **extra_fields: Any
    ) -> "User":
        email = self.normalize_email(email)
        if not email:
            raise ValueError("An email address is required.")
        # The same rules as the field validator, on the normalized value.
        # Order: ASCII, length, format; the first broken rule is reported.
        errors = normalized_email_errors(email)
        if errors:
            raise ValueError(errors[0].messages[0])
        user = self.model(email=email, **extra_fields)
        user.set_password(password)
        user.save(using=self._db)
        return user

    def create_user(
        self, email: str | None, password: str | None = None, **extra_fields: Any
    ) -> "User":
        extra_fields.setdefault("is_staff", False)
        extra_fields.setdefault("is_superuser", False)
        return self._create_user(email, password, **extra_fields)

    def create_superuser(
        self, email: str | None, password: str | None = None, **extra_fields: Any
    ) -> "User":
        extra_fields.setdefault("is_staff", True)
        extra_fields.setdefault("is_superuser", True)
        if extra_fields.get("is_staff") is not True:
            raise ValueError("Superuser must have is_staff=True.")
        if extra_fields.get("is_superuser") is not True:
            raise ValueError("Superuser must have is_superuser=True.")
        return self._create_user(email, password, **extra_fields)

    def _natural_key_queryset(self, email: object) -> QuerySet["User"]:
        # Compare with the unique constraint's own expression, Lower("email"),
        # so at most one row can match. email__iexact compares UPPER() on
        # Postgres, which can match two rows the constraint treats as distinct.
        # A non-string identifier matches nothing, so login fails with
        # DoesNotExist (which ModelBackend handles) instead of a TypeError.
        if not isinstance(email, str):
            return self.none()
        return self.alias(email_lower=Lower("email")).filter(
            email_lower=Lower(Value(self.normalize_email(email)))
        )

    def get_by_natural_key(self, email: object) -> "User":
        return self._natural_key_queryset(email).get()

    async def aget_by_natural_key(self, email: object) -> "User":
        return await self._natural_key_queryset(email).aget()


class User(AbstractUser):
    """An OPEN Account: a registered login, identified by email address.

    `User` holds login data only. Player profile data (name, ratings,
    matches, external IDs) does not live here; it lives on Player. Each
    Account creates at most one Player, its own (ADR 0002).
    """

    def check_password(self, raw_password: str | None) -> bool:
        """Django's check, False for a password that is not UTF-8 text
        (a lone surrogate from JSON), which the hasher cannot encode (#100).
        Such a password can never have been set.

        A correct password whose hash is out of date is stored again with
        the preferred hasher, as Django does, but only while the row still
        holds the hash that was checked. Another request may have set a new
        password since this Account was loaded: it stays, and this Account
        keeps the hash it was loaded with (#859). The answer is always
        about the loaded hash."""
        if raw_password is not None and not is_encodable_password(raw_password):
            return False
        checked = self.password

        def store_again(password: str) -> None:
            self.set_password(password)
            # As in Django: a newer hash is not a password change.
            self._password = None
            stored = (
                type(self)
                ._default_manager.using(self._state.db)
                .filter(pk=self.pk, password=checked)
                .update(password=self.password)
            )
            if not stored:
                self.password = checked

        return check_password(raw_password, checked, store_again)

    # Removing the inherited fields: the stubs type them as str.
    username = None  # type: ignore[assignment]
    first_name = None  # type: ignore[assignment]
    last_name = None  # type: ignore[assignment]
    email = models.EmailField(
        "email address",
        max_length=EMAIL_MAX_LENGTH,
        unique=True,
        validators=[validate_normalized_email],
    )

    USERNAME_FIELD = "email"
    EMAIL_FIELD = "email"
    REQUIRED_FIELDS: ClassVar[list[str]] = []

    # An email-keyed manager replaces the stubs' username-based UserManager.
    objects: ClassVar[UserManager] = UserManager()  # type: ignore[assignment]

    class Meta:
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                Lower("email"),
                name="accounts_user_email_ci_unique",
                violation_error_message=(
                    "An account with this email address already exists."
                ),
            ),
            # ASCII-only, so writes that skip the manager and the field
            # validator (raw save(), bulk_create, update) cannot store a
            # lookalike address either.
            models.CheckConstraint(
                condition=Q(email__regex=r"^[\x00-\x7F]*$"),
                name="accounts_user_email_ascii",
                violation_error_message=ASCII_EMAIL_MESSAGE,
            ),
        ]

    def __str__(self) -> str:
        return self.email

    def save(self, *args: Any, **kwargs: Any) -> None:
        """Save, dropping allauth's rows for addresses that are not the login.

        When a save changes `email` (staff in the admin, or any code that
        sets it), the Account's allauth EmailAddress rows for any other
        address are deleted in the same transaction. A stale row would keep
        the old address from its real owner: allauth would count it at
        sign-up and refuse to verify it for anyone else. The new address
        gets no row here; the next headless login adds one, unverified, and
        asks for verification. allauth's own change of address saves
        `email` after making the new address its primary, verified row, so
        that row is kept and only the old ones go.

        When the old address had a verified row for the Account, the
        change is more than one of case, and neither address is a
        deletion's placeholder, the old address gets the email change
        notice once the change commits (``apps.accounts.email_change``,
        #420, ADR 0081), unless the Account is inactive then (checked in
        the callback, from the stored row). The check of the old row
        runs before the old rows are deleted.

        The new sign-ins that wait for an email are told to the old
        address in the same transaction
        (``apps.accounts.devices.tell_old_address``, ADR 0047), with the
        same exceptions for an unverified address and a placeholder.

        Raw writes (`QuerySet.update`, `bulk_update`, raw SQL) skip this.
        """
        update_fields = kwargs.get("update_fields")
        checks_email = self.pk is not None and (
            update_fields is None or "email" in update_fields
        )
        if not checks_email:
            super().save(*args, **kwargs)
            return
        with transaction.atomic(using=kwargs.get("using")):
            stored = (
                type(self)
                ._default_manager.filter(pk=self.pk)
                .values_list("email", flat=True)
                .first()
            )
            super().save(*args, **kwargs)
            if stored is not None and stored != self.email:
                email_address = apps.get_model("account", "EmailAddress")
                rows = email_address.objects.filter(user_id=self.pk).alias(
                    email_lower=Lower("email")
                )
                old_verified = rows.filter(
                    email_lower=Lower(Value(stored)), verified=True
                ).exists()
                rows.exclude(email_lower=Lower(Value(self.email))).delete()
                # A case-only change names the same mailbox: no notice.
                if stored.lower() != self.email.lower():
                    using = kwargs.get("using")
                    self._tell_waiting_sign_ins(stored, old_verified, using=using)
                    if old_verified:
                        self._notify_old_address(stored, using=using)

    def _notify_old_address(self, stored: str, *, using: str | None) -> None:
        """Tell the old, verified address of the change once it commits.

        Nothing for a deletion's placeholder address, old or new. The
        callback reads the Account again and sends nothing to an inactive
        one (#420, ADR 0081).
        """
        # Imported here: the notice imports the email outbox, whose models
        # load after this one.
        from apps.accounts.deletion import is_deleted_email
        from apps.accounts.email_change import send_email_change_notice

        if is_deleted_email(stored) or is_deleted_email(self.email):
            return
        transaction.on_commit(
            partial(
                send_email_change_notice,
                self.pk,
                stored,
                timezone.now().isoformat(),
            ),
            using=using,
        )

    def _tell_waiting_sign_ins(
        self, stored: str, verified: bool, *, using: str | None
    ) -> None:
        """Tell the new sign-ins that wait to the old address, unless
        either address is a deletion's placeholder: a deletion deletes what
        waits."""
        # Imported here, as in _notify_old_address.
        from apps.accounts.deletion import is_deleted_email
        from apps.accounts.devices import tell_old_address

        if is_deleted_email(stored) or is_deleted_email(self.email):
            return
        tell_old_address(self.pk, stored, verified=verified, using=using)

    def get_full_name(self) -> str:
        """Accounts carry no name; a person's name lives on Player."""
        return ""

    def get_short_name(self) -> str:
        return self.email


class Agreement(models.TextChoices):
    """The legal agreements sign-up requires accepting (#222, ADR 0026)."""

    TERMS_OF_SERVICE = "terms_of_service", "Terms of Service"
    PRIVACY_POLICY = "privacy_policy", "Privacy Policy"


class AgreementAcceptance(models.Model):
    """One version of one legal agreement an Account accepted, and when.

    Written at sign-up for the new Account (``record_acceptance``), one row
    per agreement, with the version in settings (ADR 0026). An Account
    accepts each version once. When a version in settings moves, the
    Account accepts it again through ``accept_agreements``, which adds a
    row for the agreement that changed and keeps the older ones (#237,
    ADR 0082).
    """

    account = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="agreement_acceptances",
    )
    agreement = models.CharField(max_length=32, choices=Agreement.choices)
    version = models.PositiveIntegerField()
    accepted_at = models.DateTimeField()

    class Meta:
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["account", "agreement", "version"],
                name="accounts_agreement_acceptance_once",
                violation_error_message="This account already accepted this version.",
            ),
            models.CheckConstraint(
                condition=Q(agreement__in=Agreement.values),
                name="accounts_agreement_acceptance_agreement_valid",
                violation_error_message="Choose one of the listed agreements.",
            ),
            models.CheckConstraint(
                condition=Q(version__gte=1),
                name="accounts_agreement_acceptance_version_from_1",
                violation_error_message="A version starts at 1.",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.agreement} version {self.version}"


class NewDeviceNotice(models.Model):
    """The state of an Account's new sign-in emails (ADR 0047): when the
    last one was queued, and the sign-ins from new devices since then that
    no email has told yet.

    Written only by ``apps.accounts.devices``. It holds no IP address, user
    agent, or device value. It goes a day after the last email, once
    nothing waits.
    """

    account = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="new_device_notice",
        error_messages={"invalid": "Choose an existing account."},
    )
    last_sent_at = models.DateTimeField(null=True, blank=True)
    waiting = models.PositiveIntegerField(default=0)
    first_waiting_at = models.DateTimeField(null=True, blank=True)
    first_waiting_client = models.CharField(max_length=16, blank=True)

    class Meta:
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.CheckConstraint(
                condition=Q(waiting=0, first_waiting_at__isnull=True)
                | Q(waiting__gt=0, first_waiting_at__isnull=False),
                name="accounts_newdevicenotice_first_with_waiting",
            ),
        ]

    def __str__(self) -> str:
        # The row id only: the Account admin's delete page lists it.
        return f"New device notice {self.pk}"
