"""Webhook endpoints (#84, ADR 0134) and the event outbox (#85, ADR 0135).

A ``WebhookEndpoint`` is one https URL of one Partner Application, the
events it asked for, and the secret OPEN will sign with.

A ``WebhookEvent`` is one event for one endpoint, written in the same
transaction as the change it tells about (``apps.webhooks.outbox``). OPEN
does not send events yet: #86 signs and delivers them.

The URL and the secrets are stored encrypted (ADR 0046). The secrets are
not hashed, because OPEN must sign with them. ``__str__`` (and so
``repr``) is the OPEN Code alone, and no admin is registered.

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
from django.utils import timezone

from apps.encryption.fields import EncryptedTextField
from apps.public_ids.codes import CodeType
from apps.public_ids.models import PublicCodeModel

SECRET_PREFIX: Final = "whsec_"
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

    class Meta:
        verbose_name = "webhook event"
        indexes: ClassVar[list[models.Index]] = [
            models.Index(fields=["created_at"], name="webhooks_event_created_idx"),
        ]
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["endpoint", "event_id"],
                name="webhooks_event_once_per_endpoint",
            ),
            models.CheckConstraint(
                condition=Q(
                    event_type=WebhookEventType.RATING_UPDATED,
                    player__isnull=False,
                )
                | Q(
                    event_type__in=[
                        WebhookEventType.MATCH_CONFIRMED,
                        WebhookEventType.MATCH_UPDATED,
                        WebhookEventType.MATCH_DELETED,
                    ],
                    player__isnull=True,
                    match__isnull=False,
                ),
                name="webhooks_event_type_fits_links",
            ),
        ]

    def __str__(self) -> str:
        return str(self.event_id)
