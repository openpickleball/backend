"""Every answer of the token endpoint says that it is JSON (RFC 6749, section
5.2). django-oauth-toolkit sends some of its errors without a content type,
and Django then calls them HTML. Made-up data only."""

import base64
from typing import TYPE_CHECKING

import pytest
from django.test import Client

from apps.partners.tests.factories import approved_application

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse as Response

pytestmark = pytest.mark.django_db

SECRET = "made-up-client-secret"
RESOURCE = "not-a-uri"


def _token(client: Client, secret: str = SECRET, **fields: str) -> "Response":
    application = approved_application(client_secret=SECRET)
    basic = base64.b64encode(f"{application.client_id}:{secret}".encode()).decode()
    return client.post(
        "/oauth/token/",
        {"grant_type": "client_credentials", "scope": "matches:write", **fields},
        headers={"Authorization": f"Basic {basic}"},
    )


def test_an_invalid_resource_is_refused_in_json(client: Client) -> None:
    response = _token(client, resource=RESOURCE)

    assert response.status_code == 400
    assert response["Content-Type"] == "application/json"
    assert response.json()["error"] == "invalid_target"


def test_the_other_answers_stay_json(client: Client) -> None:
    issued = _token(client)
    refused = _token(client, secret="made-up-wrong-secret")

    assert (issued.status_code, refused.status_code) == (200, 401)
    assert issued["Content-Type"] == refused["Content-Type"] == "application/json"
    assert issued["Cache-Control"] == "no-store"
