"""The list's ``external_id`` filter checks each value like a submitted
``external_id`` (#32 review). A NUL was a 500 from Postgres. Made-up data
only.
"""

import secrets
from datetime import timedelta

import pytest
from django.test import Client
from django.utils import timezone
from oauth2_provider.models import get_access_token_model, set_token_value

from apps.partners.tests.factories import approved_application

pytestmark = pytest.mark.django_db

MATCHES = "/api/v1/partner/matches"


def _token() -> str:
    raw = secrets.token_urlsafe(32)
    token = get_access_token_model()(
        application=approved_application(),
        scope="matches:read",
        expires=timezone.now() + timedelta(hours=1),
    )
    set_token_value(token, raw)
    token.save()
    return raw


@pytest.mark.parametrize(
    ("value", "code", "message"),
    [
        ("made-up\x00id", "invalid", "The external ID has a character not allowed."),
        ("made-up\x07id", "invalid", "The external ID has a character not allowed."),
        ("   ", "blank", "Enter the external ID."),
        (
            " made-up",
            "whitespace",
            "The external ID may not start or end with a space.",
        ),
        ("m" * 129, "too_long", "Enter an external ID of at most 128 characters."),
    ],
)
def test_a_bad_external_id_value_is_a_fixed_422(
    value: str, code: str, message: str
) -> None:
    response = Client().get(
        MATCHES,
        {"external_id": ["made-up-fine", value]},
        headers={"Authorization": f"Bearer {_token()}"},
    )

    assert response.status_code == 422
    (item,) = response.json()["errors"]
    assert item["field"] == "query.external_id.1"
    assert item["code"] == code
    assert item["message"] == message
    assert value.strip() not in response.content.decode() or not value.strip()
