"""A token request with a secret that was current when it was checked,
but rotated and then revoked before its token was saved, stores no token
(#118, review finding, round 2).

django-oauth-toolkit loads the application with no lock and checks the
secret against that copy. If the owner rotates (the checked secret
becomes the previous one) and then revokes the previous secret before
the token is saved, the revocation's ``revoke_tokens`` has already run,
so a token saved afterwards would outlive it. Made deterministic here:
the rotation and revocation run right after client authentication
passed. Secrets are made up.
"""

import base64
from typing import Any

import pytest
from django.test import Client
from oauth2_provider.models import get_access_token_model

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.partners.models import PartnerApplication
from apps.partners.oauth import PartnerOAuth2Validator
from apps.partners.secrets import revoke_previous_client_secret, rotate_client_secret
from apps.partners.tests.factories import PartnerApplicationFactory, approve

pytestmark = pytest.mark.django_db

AccessToken = get_access_token_model()
LEAKED = "made-up-leaked-client-secret-for-tests"


def _token(application: PartnerApplication, secret: str) -> Any:
    pair = base64.b64encode(f"{application.client_id}:{secret}".encode()).decode()
    return Client().post(
        "/oauth/token/",
        {"grant_type": "client_credentials", "scope": "ratings:read"},
        headers={"Authorization": f"Basic {pair}"},
    )


def test_a_current_secret_rotated_and_revoked_mid_request_gets_no_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner: User = UserFactory.create(mfa=True)
    application = approve(
        PartnerApplicationFactory.create(user=owner, client_secret=LEAKED)
    )
    authenticate = PartnerOAuth2Validator.authenticate_client

    def racing(self: PartnerOAuth2Validator, request: Any, *a: Any, **k: Any) -> bool:
        passed = authenticate(self, request, *a, **k)
        if passed:
            rotate_client_secret(actor=owner, client_id=application.client_id)
            revoke_previous_client_secret(actor=owner, client_id=application.client_id)
        return passed

    monkeypatch.setattr(PartnerOAuth2Validator, "authenticate_client", racing)

    response = _token(application, LEAKED)

    assert response.status_code == 401, response.content
    assert response.json()["error"] == "invalid_client"
    assert "access_token" not in response.json()
    assert not AccessToken.objects.filter(application=application).exists()
