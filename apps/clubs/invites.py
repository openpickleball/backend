"""Invites by email to act for an Organizer (#229) or a Club (#230).

The rules here are shared by every invite model, each a subclass of
``InviteModel`` that adds what the invite is to (an Organizer, a Club)
and, for an Organizer Invite, the role it gives (a Club Invite always
gives the admin role, the only Club Role):

- An invite is to one normalized address (``normalized_invite_email``,
  the Account email rules), and lasts until ``expires_at``.
- Its key exists only in the emailed link. The row stores the key's
  SHA-256 (``hash_invite_key``), so a read of the invite table never
  gives a usable link; the plain key also sits in the queued email's
  body (``QueuedEmail``) until it is sent and deleted, as allauth's keys
  do. ``new_invite_key`` makes one.
- ``find_open_invite`` finds an unexpired invite by its key's hash. A
  key that is empty, longer than ``KEY_MAX_LENGTH``, or not ASCII is
  refused before any query.
- ``invite_matches_account`` holds only when the invite's address is the
  Account's login address (``User.email``) and that address is verified.
  A verified secondary address does not count.
- ``refuse_account`` notes on each open invite of an Organizer or a Club
  an Account that was just removed from it, and ``refuses_account`` reads
  that note: the Account cannot accept it, whatever login address it has
  later (ADR 0186). Another Account can, and a new invite has no note.
- ``invite_handle`` names an invite to the admins who list and cancel it,
  and ``invite_by_handle`` finds the open one a handle names.
- ``sweep_expired`` deletes the expired invites of one model.

Nothing here logs an address or a key.
"""

import hashlib
import secrets
from datetime import datetime
from typing import TYPE_CHECKING, Any, Final

from django.conf import settings
from django.contrib.postgres.fields import ArrayField
from django.db import models, transaction
from django.db.models import Value
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac

from apps.accounts.addresses import has_verified_login_address
from apps.accounts.validators import (
    EMAIL_MAX_LENGTH,
    normalize_email_address,
    normalized_email_errors,
)

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

# The longest key a lookup accepts; new_invite_key makes 43 characters.
KEY_MAX_LENGTH: Final = 128
# Fixed text, never the submitted value.
INVALID_EMAIL_MESSAGE: Final = "Enter a valid email address."
# An invite's handle: its keyed hash's salt and how much of it is shown.
_HANDLE_SALT: Final = "apps.clubs.invites.handle"
_HANDLE_LENGTH: Final = 32


class InvalidInviteEmail(ValueError):
    """The address is not a valid Account email. Fixed text."""

    def __init__(self) -> None:
        super().__init__(INVALID_EMAIL_MESSAGE)


class InviteModel(models.Model):
    """An invite to one address, found by its key's hash (see module).

    A subclass adds the link to what it invites to and the role, with
    its own constraints.
    """

    # Normalized like an Account's email (normalized_invite_email).
    email = models.CharField(max_length=EMAIL_MAX_LENGTH)
    # The SHA-256 hex digest of the key; the key itself is never stored.
    key_hash = models.CharField(max_length=64, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    # CASCADE: an invite follows its sender's Account (Account deletion
    # deletes the invites it sent before then).
    invited_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="+",
        error_messages={"invalid": "Choose an existing account."},
    )
    # The row ids of the Accounts removed from the Organizer or the Club
    # while this invite was open (ADR 0186): none of them may accept it. Not
    # a foreign key, so writing it takes no lock on an Account.
    refused_account_ids = ArrayField(
        models.BigIntegerField(),
        default=list,
        db_default=Value([], output_field=ArrayField(models.BigIntegerField())),
        blank=True,
        editable=False,
    )

    class Meta:
        abstract = True

    @property
    def is_open(self) -> bool:
        return self.expires_at > timezone.now()


def new_invite_key() -> str:
    """A new random key for an invite link (URL-safe, 43 characters)."""
    return secrets.token_urlsafe(32)


def hash_invite_key(key: str) -> str:
    """The stored form of an invite key: its SHA-256 hex digest."""
    return hashlib.sha256(key.encode()).hexdigest()


def normalized_invite_email(raw: str) -> str:
    """``raw`` normalized as an Account email, or ``InvalidInviteEmail``."""
    normalized = normalize_email_address(raw)
    if not normalized or normalized_email_errors(normalized):
        raise InvalidInviteEmail
    return normalized


def _usable_key(key: object) -> bool:
    return isinstance(key, str) and 0 < len(key) <= KEY_MAX_LENGTH and key.isascii()


def find_open_invite[M: InviteModel](
    queryset: models.QuerySet[M], key: str, *, now: datetime | None = None
) -> M | None:
    """The unexpired invite in ``queryset`` whose key is ``key``, or None.

    Pass a ``select_for_update()`` queryset to lock the row.
    """
    if not _usable_key(key):
        return None
    found: M | None = queryset.filter(
        key_hash=hash_invite_key(key), expires_at__gt=now or timezone.now()
    ).first()
    return found


def invite_matches_account(invite: InviteModel, account: "_User") -> bool:
    """Whether ``account`` may accept ``invite``: the invite's address is
    the Account's login address, and that address is verified."""
    if account.pk is None or invite.email != account.email:
        return False
    return has_verified_login_address(account)


def lock_invites(invites: models.QuerySet[Any]) -> None:
    """Lock ``invites`` in id order, as every change of more than one invite
    does, so two of them never stop each other. Call it before the first
    write of a transaction that changes several, with all of them."""
    list(invites.select_for_update(of=("self",)).order_by("pk").values_list("pk"))


def refuse_account(open_to: models.QuerySet[Any], account_id: int) -> None:
    """Note on each open invite in ``open_to`` that ``account_id`` may not
    accept it (ADR 0186).

    ``open_to`` holds the invites to one Organizer or Club. Call it in the
    transaction that removes the Account from there. Locks the invites in
    id order.
    """
    for invite in (
        open_to.select_for_update(of=("self",))
        .filter(expires_at__gt=timezone.now())
        .order_by("pk")
    ):
        if account_id not in invite.refused_account_ids:
            invite.refused_account_ids.append(account_id)
            invite.save(update_fields=["refused_account_ids"])


def refuses_account(invite: InviteModel, account: "_User") -> bool:
    """Whether ``account`` was removed from what ``invite`` is to while the
    invite was open. Read it on the locked row."""
    return account.pk in invite.refused_account_ids


def invite_handle(invite: InviteModel) -> str:
    """The name the API gives ``invite``: a keyed hash of its key's hash.
    It is not stored, and it says nothing of the row, the address, or the
    key."""
    digest: str = salted_hmac(
        _HANDLE_SALT, invite.key_hash, algorithm="sha256"
    ).hexdigest()
    return digest[:_HANDLE_LENGTH]


def invite_by_handle[M: InviteModel](
    open_to: models.QuerySet[M], handle: str
) -> M | None:
    """The open invite in ``open_to`` that ``handle`` names, locked, or
    None. ``open_to`` holds the invites to one Organizer or Club, so a
    handle of another one's invite finds nothing."""
    found: M | None = None
    for invite in (
        open_to.select_for_update(of=("self",))
        .filter(expires_at__gt=timezone.now())
        .order_by("pk")
    ):
        if constant_time_compare(invite_handle(invite), handle):
            found = invite
    return found


def sweep_expired(model: type[InviteModel], *, now: datetime | None = None) -> int:
    """Delete ``model``'s expired invites and return how many. One that
    another transaction holds is left for the next run."""
    with transaction.atomic():
        expired = list(
            model._default_manager.select_for_update(of=("self",), skip_locked=True)
            .filter(expires_at__lte=now or timezone.now())
            .order_by("pk")
            .values_list("pk", flat=True)
        )
        deleted, _ = model._default_manager.filter(pk__in=expired).delete()
    return int(deleted)
