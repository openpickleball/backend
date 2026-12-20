"""Webhook endpoints (#84, ADR 0134), the event outbox (#85, ADR 0135),
and the tries to send each event (#86, ADR 0136).

A ``WebhookEndpoint`` is one https URL of one Partner Application, the
events it asked for, and the secret OPEN signs with. In a sandbox the URL
may also be the partner's own machine over http (#88, ADR 0138).

A ``WebhookEvent`` is one event for one endpoint, written in the same
transaction as the change it tells about (``apps.webhooks.outbox``). It
also says when the event is due, so a lost queue message loses nothing.

A ``WebhookDelivery`` is one try to send one event, written and finished
only by ``apps.webhooks.delivery``.

OPEN turns an endpoint off when it keeps failing (#87, ADR 0137).

The URL and the secrets are stored encrypted (ADR 0046). The secrets are
not hashed, because OPEN must sign with them. ``__str__`` (and so
``repr``) is the OPEN Code alone. Only the deliveries have an admin page,
which shows no URL, secret, or body (``apps.webhooks.admin``, #87).

Write endpoints only through ``apps.webhooks.services``: it checks the URL,
keeps the limit, and records the Audit Events. ``bulk_create`` and
``QuerySet.update`` skip the OPEN Code.
"""

import base64
import secrets
from typing import ClassVar, Final
from uuid import uuid4

from django.conf import settings
from django.contrib.postgres.fields import ArrayField
from django.db import models
from django.db.models import Q
from django.db.models.functions import Now
from django.utils import timezone

from apps.encryption.fields import EncryptedTextField
from apps.public_ids.codes import CodeType
from apps.public_ids.models import PublicCodeModel

SECRET_PREFIX: Final = "whsec_"  # noqa: S105 - the prefix only, the secret is random
_SECRET_BYTES: Final = 32


def generate_secret() -> str:
    """A new signing secret: ``whsec_`` and 32 random bytes as standard
    base64 (``+``, ``/``, and ``=``, not the urlsafe alphabet), the
    Standard Webhooks format for a symmetric secret."""
    random_bytes = secrets.token_bytes(_SECRET_BYTES)
    return SECRET_PREFIX + base64.b64encode(random_bytes).decode("ascii")


class WebhookEventType(models.TextChoices):
    """What an endpoint can ask to hear about. Stored in this order."""

    RATING_UPDATED = "rating.updated", "Rating updated"
    MATCH_CONFIRMED = "match.confirmed", "Match confirmed"
    MATCH_UPDATED = "match.updated", "Match updated"
    MATCH_DELETED = "match.deleted", "Match deleted"


class WebhookEventStatus(models.TextChoices):
    """Where an event stands. Only a pending one is ever sent."""

    PENDING = "pending", "Pending"
    DELIVERED = "delivered", "Delivered"
    # OPEN gave up: the receiver refused it for good, or the last try failed.
    FAILED = "failed", "Failed"
    # Too old to send, or from before OPEN sent events at all.
    EXPIRED = "expired", "Expired"


class DeliveryError(models.TextChoices):
    """Why a try got no answer. Never more than the kind of error."""

    TIMEOUT = "timeout", "Timeout"
    TLS = "tls", "TLS error"
    CONNECTION = "connection", "Connection error"
    PROTOCOL = "protocol", "Protocol error"
    DNS = "dns", "The name did not resolve"
    REFUSED = "refused", "OPEN may not send to the URL"
    INTERRUPTED = "interrupted", "The worker stopped before the end"


class WebhookEndpoint(PublicCodeModel):
    """One URL of one Partner Application, with its events and secrets."""

    public_code_type = CodeType.WEBHOOK_ENDPOINT

    application = models.ForeignKey(
        settings.OAUTH2_PROVIDER_APPLICATION_MODEL,
        on_delete=models.CASCADE,
        related_name="webhook_endpoints",
    )
    # Encrypted: a webhook URL often holds a secret in its path or query.
    url = EncryptedTextField()
    events = ArrayField(
        models.CharField(max_length=32, choices=WebhookEventType.choices)
    )
    secret = EncryptedTextField()
    # The secret the latest rotation replaced, valid until the expiry. It
    # stays on the row, unused, until the next rotation.
    previous_secret = EncryptedTextField(null=True, blank=True)
    previous_secret_expires_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now, editable=False)
    # Set while the endpoint is off. The one source of the active flag.
    disabled_at = models.DateTimeField(null=True, blank=True)
    # After a failed try OPEN leaves the endpoint alone until this time,
    # longer after each failure in a row (``apps.webhooks.delivery``). The
    # database defaults let the release before #86 still insert a row.
    resting_until = models.DateTimeField(null=True, blank=True)
    failures_in_a_row = models.PositiveSmallIntegerField(default=0, db_default=0)
    # When the first try after the last 2xx failed (#87, ADR 0137). Empty
    # while the endpoint works.
    failing_since = models.DateTimeField(null=True, blank=True)
    # Whether OPEN, not the partner, wrote ``disabled_at``. Read it through
    # ``is_off_by_open``: the release before #87 turns an endpoint on without
    # clearing it, so no constraint ties the two together.
    disabled_by_open = models.BooleanField(default=False, db_default=False)

    class Meta:
        verbose_name = "webhook endpoint"
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.CheckConstraint(
                condition=Q(events__len__gt=0),
                name="webhooks_endpoint_events_not_empty",
            ),
            models.CheckConstraint(
                condition=Q(
                    previous_secret__isnull=True,
                    previous_secret_expires_at__isnull=True,
                )
                | Q(
                    previous_secret__isnull=False,
                    previous_secret_expires_at__isnull=False,
                ),
                name="webhooks_endpoint_previous_secret_pair",
            ),
        ]

    def __str__(self) -> str:
        return self.public_code

    @property
    def is_active(self) -> bool:
        """Whether the endpoint is on."""
        return self.disabled_at is None

    @property
    def is_off_by_open(self) -> bool:
        """Whether the endpoint is off because OPEN turned it off."""
        return self.disabled_by_open and not self.is_active


class WebhookEvent(models.Model):
    """One event waiting for one endpoint: the outbox row (#85).

    ``event_id`` is the same on each endpoint of one application that
    gets the event, so a receiver with two endpoints can tell it is one,
    and differs between applications. ``payload`` is the whole JSON body,
    stored as it will be sent and never rebuilt. A rating event names its
    ``player`` and a match event its ``match``, so the rules can be
    checked again before it is sent. A rating event also has a ``match``
    when, and only when, its body names that match, so the check before
    sending can take the match out (``outbox.recheck_event``). The payload of a rating event is
    personal data: the row goes with the player's Account deletion, and
    with the daily sweep. It is not shown in the admin.

    ``is_test`` marks a Webhook Test Event (#88, ADR 0138): made-up data a
    partner asked for in a sandbox. It names no player and no match, and
    every other event names one, so neither can pass as the other.

    ``next_attempt_at`` says when the event is due, and only a pending one
    has it. While a try runs it is the end of that try's lease. Every
    column that decides this has a database default, since the release
    before #86 writes rows without them while it is being replaced.
    """

    event_id = models.UUIDField(default=uuid4, editable=False)
    endpoint = models.ForeignKey(
        WebhookEndpoint, on_delete=models.CASCADE, related_name="webhook_events"
    )
    event_type = models.CharField(max_length=32, choices=WebhookEventType.choices)
    payload = models.JSONField()
    player = models.ForeignKey(
        "players.Player",
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="webhook_events",
    )
    match = models.ForeignKey(
        "matches.Match",
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="webhook_events",
    )
    created_at = models.DateTimeField(default=timezone.now, editable=False)
    status = models.CharField(
        max_length=16,
        choices=WebhookEventStatus.choices,
        default=WebhookEventStatus.PENDING,
        db_default=WebhookEventStatus.PENDING,
    )
    # How many tries were started.
    attempts = models.PositiveSmallIntegerField(default=0, db_default=0)
    next_attempt_at = models.DateTimeField(
        null=True, blank=True, default=timezone.now, db_default=Now()
    )
    # When it was delivered, failed, or expired.
    finished_at = models.DateTimeField(null=True, blank=True)
    is_test = models.BooleanField(default=False, db_default=False, editable=False)

    class Meta:
        verbose_name = "webhook event"
        indexes: ClassVar[list[models.Index]] = [
            models.Index(fields=["created_at"], name="webhooks_event_created_idx"),
            models.Index(
                fields=["next_attempt_at"],
                condition=Q(status=WebhookEventStatus.PENDING),
                name="webhooks_event_due_idx",
            ),
        ]
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["endpoint", "event_id"],
                name="webhooks_event_once_per_endpoint",
            ),
            models.CheckConstraint(
                condition=Q(
                    is_test=False,
                    event_type=WebhookEventType.RATING_UPDATED,
                    player__isnull=False,
                )
                | Q(
                    is_test=False,
                    event_type__in=[
                        WebhookEventType.MATCH_CONFIRMED,
                        WebhookEventType.MATCH_UPDATED,
                        WebhookEventType.MATCH_DELETED,
                    ],
                    player__isnull=True,
                    match__isnull=False,
                )
                | Q(
                    is_test=True,
                    event_type__in=WebhookEventType.values,
                    player__isnull=True,
                    match__isnull=True,
                ),
                name="webhooks_event_type_fits_links",
            ),
            models.CheckConstraint(
                condition=Q(
                    status=WebhookEventStatus.PENDING,
                    next_attempt_at__isnull=False,
                    finished_at__isnull=True,
                )
                | Q(
                    status__in=[
                        WebhookEventStatus.DELIVERED,
                        WebhookEventStatus.FAILED,
                        WebhookEventStatus.EXPIRED,
                    ],
                    next_attempt_at__isnull=True,
                    finished_at__isnull=False,
                ),
                name="webhooks_event_due_only_while_pending",
            ),
        ]

    def __str__(self) -> str:
        return str(self.event_id)


class WebhookDelivery(models.Model):
    """One try to send one event (#86): when, how long, and what came back.

    ``status_code`` is the receiver's answer and ``error`` the kind of
    error when there was none. Both are empty while the try runs. The row
    holds no body, URL, or answer text. It stays when the check before
    sending drops its event, so it names no player and no match. Every
    other deletion of an event deletes its tries (``outbox.delete_events``
    and the sweep).
    """

    webhook_event = models.ForeignKey(
        WebhookEvent,
        null=True,
        on_delete=models.SET_NULL,
        related_name="deliveries",
        # The unique constraint's index starts with it.
        db_index=False,
    )
    # The ID that was sent, kept when the event is gone.
    event_id = models.UUIDField(editable=False)
    endpoint = models.ForeignKey(
        WebhookEndpoint,
        on_delete=models.CASCADE,
        related_name="deliveries",
        # The index on the start time starts with it.
        db_index=False,
    )
    event_type = models.CharField(max_length=32, choices=WebhookEventType.choices)
    attempt = models.PositiveSmallIntegerField()
    started_at = models.DateTimeField(default=timezone.now, editable=False)
    duration_ms = models.PositiveIntegerField(null=True, blank=True)
    status_code = models.PositiveSmallIntegerField(null=True, blank=True)
    error = models.CharField(max_length=16, choices=DeliveryError.choices, blank=True)

    class Meta:
        verbose_name = "webhook delivery"
        verbose_name_plural = "webhook deliveries"
        indexes: ClassVar[list[models.Index]] = [
            models.Index(
                fields=["endpoint", "started_at"], name="webhooks_delivery_endpoint_idx"
            ),
        ]
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["webhook_event", "attempt"], name="webhooks_delivery_once"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.event_id} try {self.attempt}"
