"""Factories for webhook endpoints and events. Made-up data only."""

import secrets
from datetime import timedelta

from django.utils import timezone
from factory.declarations import LazyFunction, SelfAttribute, SubFactory
from factory.django import DjangoModelFactory
from oauth2_provider.models import get_access_token_model, set_token_value

from apps.accounts.models import User
from apps.matches.tests.factories import MatchFactory
from apps.partners.models import PartnerApplication
from apps.partners.tests.factories import approved_application
from apps.webhooks.models import (
    WebhookDelivery,
    WebhookEndpoint,
    WebhookEvent,
    WebhookEventType,
    generate_secret,
)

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


class WebhookEventFactory(DjangoModelFactory[WebhookEvent]):
    """A match event for a new endpoint, with an empty body. A rating
    event passes ``event_type``, ``player``, and ``match=None``."""

    class Meta:
        model = WebhookEvent

    endpoint = SubFactory(WebhookEndpointFactory)  # type: ignore[no-untyped-call]
    event_type = WebhookEventType.MATCH_CONFIRMED
    payload = LazyFunction(dict)  # type: ignore[no-untyped-call]
    match = SubFactory(MatchFactory)  # type: ignore[no-untyped-call]


class WebhookDeliveryFactory(DjangoModelFactory[WebhookDelivery]):
    """The first try of a new event, with no result yet."""

    class Meta:
        model = WebhookDelivery

    webhook_event = SubFactory(WebhookEventFactory)  # type: ignore[no-untyped-call]
    event_id = SelfAttribute("webhook_event.event_id")  # type: ignore[no-untyped-call]
    endpoint = SelfAttribute("webhook_event.endpoint")  # type: ignore[no-untyped-call]
    event_type = SelfAttribute("webhook_event.event_type")  # type: ignore[no-untyped-call]
    attempt = 1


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
