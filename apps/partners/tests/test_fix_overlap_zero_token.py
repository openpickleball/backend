"""With an overlap of 0 hours the old secret stops at rotation (#118,
criterion 3, review finding). Secrets are made up."""

import base64
from typing import Any

import pytest
from django.test import Client, override_settings

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.partners.models import PartnerApplication
from apps.partners.secrets import rotate_client_secret
from apps.partners.tests.factories import PartnerApplicationFactory, approve

pytestmark = pytest.mark.django_db

OLD = "made-up-old-client-secret-for-tests"


def _token(application: PartnerApplication, secret: str) -> Any:
    pair = base64.b64encode(f"{application.client_id}:{secret}".encode()).decode()
    return Client().post(
        "/oauth/token/",
        {"grant_type": "client_credentials", "scope": "ratings:read"},
        headers={"Authorization": f"Basic {pair}"},
    )


@override_settings(PARTNER_CLIENT_SECRET_OVERLAP_HOURS=0)
def test_the_old_secret_fails_at_once_and_the_new_one_works() -> None:
    owner: User = UserFactory.create(mfa=True)
    application = approve(
        PartnerApplicationFactory.create(user=owner, client_secret=OLD)
    )
    assert _token(application, OLD).status_code == 200

    new = rotate_client_secret(actor=owner, client_id=application.client_id)

    old_answer = _token(application, OLD)
    assert old_answer.status_code == 401, old_answer.content
    assert old_answer.json()["error"] == "invalid_client"
    assert "access_token" not in old_answer.json()
    new_answer = _token(application, new.client_secret)
    assert new_answer.status_code == 200, new_answer.content
    assert new_answer.json()["access_token"]
