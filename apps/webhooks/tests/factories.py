"""Factories for webhook endpoints. Made-up data only."""

import secrets
from datetime import timedelta

from django.utils import timezone
from factory.declarations import LazyFunction
from factory.django import DjangoModelFactory
from oauth2_provider.models import get_access_token_model, set_token_value

from apps.accounts.models import User
from apps.partners.models import PartnerApplication
from apps.partners.tests.factories import approved_application
from apps.webhooks.models import WebhookEndpoint, WebhookEventType, generate_secret

# The path is a marker: no answer but the owner's, and no log line or Audit
# Event, may hold it.
URL_MARKER = "made-up-url-marker"
URL = f"https://hooks.example.com/open/{URL_MARKER}"


class WebhookEndpointFactory(DjangoModelFactory[WebhookEndpoint]):
    """An active endpoint of a new approved application."""

    class Meta:
        model = WebhookEndpoint

    # factory_boy's declarations carry no type hints.
    application = LazyFunction(approved_application)  # type: ignore[no-untyped-call]
    url = URL
    events = LazyFunction(lambda: [WebhookEventType.MATCH_CONFIRMED])  # type: ignore[no-untyped-call]
    secret = LazyFunction(generate_secret)  # type: ignore[no-untyped-call]


def access_token(
    application: PartnerApplication,
    scope: str = "webhooks:manage",
    *,
    user: User | None = None,
) -> str:
    """A stored access token for ``application``; returns the raw token."""
    raw = secrets.token_urlsafe(32)
    token = get_access_token_model()(
        application=application,
        user=user,
        scope=scope,
        expires=timezone.now() + timedelta(hours=1),
    )
    set_token_value(token, raw)
    token.save()
    return raw
