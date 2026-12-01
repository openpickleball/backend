"""A refused list filter is reported at its own query name (#32 review):
``query.status``, like ``query.external_id`` and ``query.held``, never
under the view's parameter name. Made-up data only.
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
    ("params", "field"),
    [
        ({"status": ["confirmed", "made-up-status"]}, "query.status.1"),
        ({"held": "made-up"}, "query.held"),
    ],
)
def test_a_refused_filter_names_its_own_query_parameter(
    params: dict[str, str | list[str]], field: str
) -> None:
    response = Client().get(
        MATCHES, params, headers={"Authorization": f"Bearer {_token()}"}
    )

    assert response.status_code == 422
    assert [item["field"] for item in response.json()["errors"]] == [field]
    assert "made-up" not in response.content.decode()
