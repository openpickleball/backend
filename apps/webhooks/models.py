"""Webhook endpoints: where a Partner Application wants events (#84, ADR 0134).

A ``WebhookEndpoint`` is one https URL of one Partner Application, the
events it asked for, and the secret OPEN will sign with. OPEN does not
send events yet: #85 creates them and #86 signs and delivers them.

The URL and the secrets are stored encrypted (ADR 0046). The secrets are
not hashed, because OPEN must sign with them. ``__str__`` (and so
``repr``) is the OPEN Code alone, and no admin is registered.

Write rows only through ``apps.webhooks.services``: it checks the URL,
keeps the limit, and records the Audit Events. ``bulk_create`` and
``QuerySet.update`` skip the OPEN Code.
"""

import base64
import secrets
from typing import ClassVar, Final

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
