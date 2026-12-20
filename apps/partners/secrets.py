"""Self-serve client secret rotation for Partner Applications (#118).

Client authentication is security-sensitive (CLAUDE.md, hard rule 8).

- ``rotate_client_secret``: the owner, with MFA (``MFANeeded``), gives
  its application a new client secret from django-oauth-toolkit's
  ``generate_client_secret``, the generator registration uses. The new
  secret is stored hashed and returned only in the result, once; it is
  never logged or recorded. The old secret's stored hash becomes the
  previous secret, which still authenticates the application at the
  token endpoint until ``PARTNER_CLIENT_SECRET_OVERLAP_HOURS`` have
  passed (0 ends it at once), so the partner can switch without
  downtime. Existing tokens keep working. A second rotation during an
  overlap makes the current secret the previous one, with a new overlap,
  and the older previous secret stops at once: only one is ever kept.
- ``revoke_previous_client_secret``: the owner, with MFA, ends the
  previous secret at once and every token of the application
  (``apps.partners.approval.revoke_tokens``), since a token does not
  record which secret obtained it. The partner gets a new token with the
  new secret. With no previous secret still in its overlap it is
  ``Conflict`` (``no_previous_secret``) and nothing changes.

Both refuse a revoked application (``Conflict``, ``application_revoked``)
and allow an unapproved or suspended one (a suspended one may be
suspended because its secret leaked). Another Account's application, an
unknown ``client_id``, one that is empty, over 255 characters, or holds
a control or non-printable character (before any query), and an
inactive Account get ``NotFound``. Each success records one Audit Event
(``oauth_app.secret_rotate`` or ``oauth_app.secret_revoke``) whose
``before`` and ``after`` hold only ``overlap_ends_at`` (when the previous
secret stops, or null) and, for a revocation's ``after``,
``credentials_ended``. Neither key names a secret or a token, which
``record_event`` would redact. A refusal writes and records nothing.

Lock order: the Account ``FOR KEY SHARE`` (``hold_active_account``), then
the application ``FOR UPDATE``, as the production access request takes
them. No Organizer is locked: rotation does not change who acts for one.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, Final

from django.conf import settings
from django.core.serializers.json import DjangoJSONEncoder
from django.db import transaction
from django.utils import timezone
from oauth2_provider.generators import generate_client_secret

from apps.accounts.locks import hold_active_account
from apps.accounts.mfa import has_mfa
from apps.audit.models import AuditAction
from apps.audit.services import record_event
from apps.partners.approval import revoke_tokens
from apps.partners.models import SECRET_ROTATION_FIELDS, PartnerApplication
from apps.partners.registration import (
    REVOKED_MESSAGE,
    Conflict,
    MFANeeded,
    NotFound,
    is_client_id,
)
from config.conflicts import ConflictCode

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

NO_PREVIOUS_SECRET_MESSAGE: Final = (
    "This application has no previous client secret that still works."  # noqa: S105 - an error message
)
# The Audit Event keys. Never "secret" or "token": record_event redacts both.
_OVERLAP_KEY: Final = "overlap_ends_at"
_ENDED_KEY: Final = "credentials_ended"


@dataclass(frozen=True)
class RotatedSecret:
    """The rotated application, its new raw client secret (shown once),
    and when the previous secret stops working (None when it already
    has)."""

    application: PartnerApplication
    client_secret: str
    previous_secret_expires_at: datetime | None


def rotate_client_secret(*, actor: "_User", client_id: str) -> RotatedSecret:
    """Give ``actor``'s application a new client secret. See the module
    docstring."""
    with transaction.atomic():
        locked = _lock_own(actor, client_id)
        before = _overlap(locked)
        hours = settings.PARTNER_CLIENT_SECRET_OVERLAP_HOURS
        if hours > 0:
            # The stored hash, read under the row lock: never rehashed.
            locked.previous_client_secret = locked.client_secret
            locked.previous_client_secret_expires_at = timezone.now() + timedelta(
                hours=hours
            )
        else:
            locked.previous_client_secret = ""
            locked.previous_client_secret_expires_at = None
        secret = generate_client_secret()
        # The model hashes the raw secret on save.
        locked.client_secret = secret
        locked.save(update_fields=["client_secret", *SECRET_ROTATION_FIELDS])
        record_event(
            action=AuditAction.OAUTH_APP_SECRET_ROTATE,
            target=locked,
            actor=actor,
            before=before,
            after=_overlap(locked),
        )
    return RotatedSecret(
        application=locked,
        client_secret=secret,
        previous_secret_expires_at=locked.previous_client_secret_expires_at,
    )


def revoke_previous_client_secret(*, actor: "_User", client_id: str) -> int:
    """End ``actor``'s application's previous client secret and every
    token of the application. Returns how many tokens ended. See the
    module docstring."""
    with transaction.atomic():
        locked = _lock_own(actor, client_id)
        if locked.previous_secret_expires_at is None:
            raise Conflict(ConflictCode.NO_PREVIOUS_SECRET, NO_PREVIOUS_SECRET_MESSAGE)
        before = _overlap(locked)
        locked.previous_client_secret = ""
        locked.previous_client_secret_expires_at = None
        locked.save(update_fields=list(SECRET_ROTATION_FIELDS))
        ended = revoke_tokens(locked)
        record_event(
            action=AuditAction.OAUTH_APP_SECRET_REVOKE,
            target=locked,
            actor=actor,
            before=before,
            after={**_overlap(locked), _ENDED_KEY: ended},
        )
    return ended


def _lock_own(actor: "_User", client_id: str) -> PartnerApplication:
    """``actor``'s application ``client_id``, locked ``FOR UPDATE`` after
    the Account is held, refused when revoked. Call inside the write
    transaction."""
    if not has_mfa(actor):
        raise MFANeeded
    if not is_client_id(client_id):
        raise NotFound
    if actor.pk is None or not hold_active_account(actor.pk):
        raise NotFound
    locked = (
        PartnerApplication.objects.select_for_update()
        .filter(client_id=client_id, user_id=actor.pk)
        .first()
    )
    if locked is None:
        raise NotFound
    if locked.revoked_at is not None:
        raise Conflict(ConflictCode.APPLICATION_REVOKED, REVOKED_MESSAGE)
    return locked


def _overlap(application: PartnerApplication) -> dict[str, Any]:
    """When the previous secret stops, as the Audit Event stores a time,
    or None when there is none that still works."""
    expires = application.previous_secret_expires_at
    return {_OVERLAP_KEY: DjangoJSONEncoder().default(expires) if expires else None}
