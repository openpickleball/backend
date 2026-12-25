"""The token save rereads ``is_sandbox`` with the rest of the approval (#74).

``PartnerApplication.is_approved`` is false for an ``is_sandbox`` row
outside a sandbox deployment (ADR 0114). The token save reads the row
again under its share lock and checks ``is_approved``, so it must read
``is_sandbox`` too, or a row marked a sandbox one after the request
authenticated still gets a token. Secrets are made up.
"""

import base64
from typing import Any

import pytest
from django.test import Client, override_settings
from oauth2_provider.models import get_access_token_model

from apps.partners.models import PartnerApplication
from apps.partners.oauth import PartnerOAuth2Validator
from apps.partners.tests.factories import approved_application

pytestmark = pytest.mark.django_db

SECRET = "made-up-client-secret-for-the-reread-test"


@override_settings(OPEN_SANDBOX=False)
def test_a_row_marked_sandbox_mid_request_gets_no_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    application = approved_application(client_secret=SECRET)
    authenticate = PartnerOAuth2Validator.authenticate_client

    def racing(self: PartnerOAuth2Validator, request: Any, *a: Any, **k: Any) -> bool:
        passed = authenticate(self, request, *a, **k)
        PartnerApplication.objects.filter(pk=application.pk).update(is_sandbox=True)
        return passed

    monkeypatch.setattr(PartnerOAuth2Validator, "authenticate_client", racing)
    pair = base64.b64encode(f"{application.client_id}:{SECRET}".encode()).decode()

    response = Client().post(
        "/oauth/token/",
        {"grant_type": "client_credentials", "scope": "ratings:read"},
        headers={"Authorization": f"Basic {pair}"},
    )

    assert response.status_code == 401, response.content
    assert response.json()["error"] == "invalid_client"
    assert not get_access_token_model().objects.filter(application=application).exists()
