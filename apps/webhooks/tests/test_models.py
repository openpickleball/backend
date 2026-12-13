"""The webhook endpoint row (#84): its code, encryption, and constraints."""

import base64
import secrets
from datetime import timedelta

import pytest
from django.db import IntegrityError, connection, transaction
from django.utils import timezone

from apps.webhooks.models import WebhookEndpoint, WebhookEventType, generate_secret
from apps.webhooks.tests.factories import URL, WebhookEndpointFactory


def test_a_secret_is_32_random_bytes_behind_a_prefix(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Standard base64, as the Standard Webhooks format serializes a
    # secret: these bytes encode to its "+" and "/", never "-" and "_".
    monkeypatch.setattr(
        secrets, "token_bytes", lambda size: b"\xfb\xff\xfe" * 10 + b"\xfb\xff"
    )
    assert generate_secret() == "whsec_" + "+//+" * 10 + "+/8="
    monkeypatch.undo()

    secret = generate_secret()

    assert secret.startswith("whsec_")
    assert len(base64.b64decode(secret.removeprefix("whsec_"), validate=True)) == 32
    assert generate_secret() != secret


@pytest.mark.django_db
def test_an_endpoint_gets_a_code_and_shows_only_it() -> None:
    endpoint = WebhookEndpointFactory.create()

    assert endpoint.public_code.startswith("W-")
    assert str(endpoint) == endpoint.public_code
    assert URL not in repr(endpoint)
    assert endpoint.secret not in repr(endpoint)


@pytest.mark.django_db
def test_the_url_and_both_secrets_are_stored_encrypted() -> None:
    endpoint = WebhookEndpointFactory.create(
        previous_secret=generate_secret(),
        previous_secret_expires_at=timezone.now() + timedelta(hours=1),
    )
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT url, secret, previous_secret FROM webhooks_webhookendpoint"
            " WHERE id = %s",
            [endpoint.pk],
        )
        stored = cursor.fetchone()

    plain = (endpoint.url, endpoint.secret, endpoint.previous_secret)
    for raw, value in zip(stored, plain, strict=True):
        assert value not in raw
    read = WebhookEndpoint.objects.get(pk=endpoint.pk)
    assert (read.url, read.secret, read.previous_secret) == plain


@pytest.mark.django_db
def test_an_endpoint_is_active_until_it_is_disabled() -> None:
    endpoint = WebhookEndpointFactory.create()
    assert endpoint.is_active

    endpoint.disabled_at = timezone.now()
    assert not endpoint.is_active


@pytest.mark.django_db
@pytest.mark.parametrize(
    "values",
    [
        {"events": []},
        {"previous_secret": "made-up", "previous_secret_expires_at": None},
        {"previous_secret": None, "previous_secret_expires_at": timezone.now()},
    ],
)
def test_the_database_refuses_a_half_written_row(values: dict[str, object]) -> None:
    with pytest.raises(IntegrityError), transaction.atomic():
        WebhookEndpointFactory.create(**values)


def test_the_events_are_the_four_the_issue_names() -> None:
    assert WebhookEventType.values == [
        "rating.updated",
        "match.confirmed",
        "match.updated",
        "match.deleted",
    ]
