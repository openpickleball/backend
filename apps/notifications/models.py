"""In-app notifications and web push subscriptions (issue #369, ADR 0075).

A ``Notification`` is a kind and a pointer (a Match, or the data export
for ``data_export_ready``), never text: the app builds the wording from
the kind and reads the Match through the match API. It goes to exactly
the Accounts the matching email goes to, and also to a player who turned
the recorded match emails off (#303), and the sweep deletes it 90
days after creation or beyond the newest 500 of its Account.

A ``PushSubscription`` is one browser's web push subscription: its
endpoint and keys, encrypted (ADR 0046), and a keyed hash of the endpoint
that is unique, so the same browser registering again updates its row.
It is linked to the session that registered it, so signing out of that
device deletes it; a session that only times out keeps it (a soft link)
until the sweep deletes it 60 days after its last registration.

No admin is registered, and ``__str__`` never shows the Account, the
Match, or the endpoint.
"""

from typing import ClassVar, Final

from django.conf import settings
from django.db import models
from django.db.models import Q
from django.utils import timezone
from django.utils.crypto import salted_hmac

from apps.encryption.fields import EncryptedTextField


class NotificationKind(models.TextChoices):
    """What a notification is about. The app words each one."""

    MATCH_CONFIRMATION_REQUESTED = (
        "match_confirmation_requested",
        "Match confirmation requested",
    )
    MATCH_DISPUTED = "match_disputed", "Match disputed"
    MATCH_HELD = "match_held", "Match held"
    MATCH_RECORDED = "match_recorded", "Match recorded"
    MATCH_VOIDED = "match_voided", "Match voided"
    MATCH_VOID_DISPUTED = "match_void_disputed", "Match void disputed"
    DATA_EXPORT_READY = "data_export_ready", "Data export ready"


# The kinds that point at a Match.
MATCH_KINDS: Final = frozenset(NotificationKind) - {NotificationKind.DATA_EXPORT_READY}


class Notification(models.Model):
    """One notice for one Account, shown in the app."""

    account = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="notifications",
    )
    kind = models.CharField(max_length=40, choices=NotificationKind.choices)
    # Matches are never deleted (the Ledger), so the link protects them.
    match = models.ForeignKey(
        "matches.Match",
        on_delete=models.PROTECT,
        related_name="+",
        null=True,
        blank=True,
    )
    # Only for data_export_ready: the notification goes with its export,
    # so it never outlives the emailed link.
    data_export = models.ForeignKey(
        "exports.DataExport",
        on_delete=models.CASCADE,
        related_name="+",
        null=True,
        blank=True,
    )
    created_at = models.DateTimeField(default=timezone.now, db_index=True)
    read_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes: ClassVar[list[models.Index]] = [
            models.Index(
                fields=["account", "-created_at", "-id"],
                name="notif_account_newest",
            ),
        ]
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.CheckConstraint(
                condition=Q(kind__in=NotificationKind.values),
                name="notifications_notification_kind_valid",
            ),
            models.CheckConstraint(
                condition=(
                    Q(
                        kind__in=sorted(MATCH_KINDS),
                        match__isnull=False,
                        data_export__isnull=True,
                    )
                    | Q(
                        kind=NotificationKind.DATA_EXPORT_READY,
                        match__isnull=True,
                        data_export__isnull=False,
                    )
                ),
                name="notifications_notification_points_at_its_kind",
            ),
        ]

    def __str__(self) -> str:
        return f"Notification {self.pk} ({self.kind})"


_ENDPOINT_HASH_SALT = "apps.notifications.models.endpoint_hash"


def endpoint_hash(endpoint: str) -> str:
    """A keyed hash of a push endpoint, so a browser's row is found again."""
    digest: str = salted_hmac(
        _ENDPOINT_HASH_SALT, endpoint, algorithm="sha256"
    ).hexdigest()
    return digest


class PushSubscription(models.Model):
    """One browser's web push subscription for an Account."""

    account = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="push_subscriptions",
    )
    # The session that registered it. Sign-out of that device deletes the
    # subscription; a session that only times out leaves it, naming a row
    # that is gone. A soft link: no database constraint and no cascade, so
    # deleting a session never touches or waits on a subscription row
    # (Postgres never reuses the id). Compare ``session_id``; never follow
    # ``session``, which may be gone.
    session = models.ForeignKey(
        "usersessions.UserSession",
        on_delete=models.DO_NOTHING,
        db_constraint=False,
        related_name="+",
        null=True,
        blank=True,
    )
    # The URL the browser's push service gave, and the browser's keys
    # (RFC 8291): encrypted, since the endpoint identifies a device and
    # auth is a secret.
    endpoint = EncryptedTextField()
    endpoint_hash = models.CharField(max_length=64, unique=True)
    p256dh = EncryptedTextField()
    auth = EncryptedTextField()
    created_at = models.DateTimeField(default=timezone.now)
    # When the app last registered it: the sweep's clock and the order in
    # which the per-Account limit deletes.
    last_used_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        indexes: ClassVar[list[models.Index]] = [
            models.Index(
                fields=["account", "last_used_at"],
                name="push_account_last_used",
            ),
        ]

    def __str__(self) -> str:
        return f"PushSubscription {self.pk}"
