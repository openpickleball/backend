"""A client_id outside django-oauth-toolkit's charset is a 404 (#430).

A path holding a NUL reached the ORM, and Postgres refused it with a
500. Every client_id that is not 1 to 100 ASCII letters and digits gets
the unknown-id 404 before any query, in the API and in the service.
Made-up data only.
"""

from typing import Any

import pytest
from allauth.account.models import EmailAddress
from django.test import Client

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.partners.registration import NotFound, request_production_access

pytestmark = pytest.mark.django_db

BASE = "/api/v1/me/partner-applications"
NOT_FOUND = {"code": "not_found", "message": "Not found.", "errors": []}
BAD_IDS = ["a%00b", "a%C3%A9b", "a-b", "a%20b"]


def _client() -> Client:
    account: User = UserFactory.create(mfa=True)
    EmailAddress.objects.create(user=account, email=account.email, verified=True)
    client = Client()
    client.force_login(account)
    return client


@pytest.mark.parametrize("client_id", BAD_IDS)
def test_get_with_a_bad_client_id_is_404(client_id: str) -> None:
    response = _client().get(f"{BASE}/{client_id}")

    assert response.status_code == 404
    assert response.json() == NOT_FOUND


@pytest.mark.parametrize("client_id", BAD_IDS)
def test_the_request_with_a_bad_client_id_is_404(client_id: str) -> None:
    response: Any = _client().post(
        f"{BASE}/{client_id}/production-request",
        data="{}",
        content_type="application/json",
    )

    assert response.status_code == 404
    assert response.json() == NOT_FOUND


@pytest.mark.parametrize("client_id", ["a\x00b", "", "a" * 101, "a-b"])
def test_the_service_refuses_a_bad_client_id(client_id: str) -> None:
    owner: User = UserFactory.create(mfa=True)

    with pytest.raises(NotFound):
        request_production_access(
            actor=owner, client_id=client_id, requested_scope_set=None
        )
