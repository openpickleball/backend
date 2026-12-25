"""A token request with the previous secret that races its revocation
stores no token (#118, review finding).

django-oauth-toolkit loads the application without a lock and checks the
secret before it saves the token. If the owner revokes the previous
secret between the two, the revocation's ``revoke_tokens`` has already
run, so a token saved afterwards would live out its lifetime. The race is
made deterministic here: the revocation runs right after client
authentication passed. Secrets are made up.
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
OLD = "made-up-old-client-secret-for-tests"


def _token(application: PartnerApplication, secret: str) -> Any:
    pair = base64.b64encode(f"{application.client_id}:{secret}".encode()).decode()
    return Client().post(
        "/oauth/token/",
        {"grant_type": "client_credentials", "scope": "ratings:read"},
        headers={"Authorization": f"Basic {pair}"},
    )


@pytest.fixture
def rotated() -> tuple[PartnerApplication, User, str]:
    owner: User = UserFactory.create(mfa=True)
    application = approve(
        PartnerApplicationFactory.create(user=owner, client_secret=OLD)
    )
    new = rotate_client_secret(actor=owner, client_id=application.client_id)
    return application, owner, new.client_secret


@pytest.fixture
def revoke_after_authentication(
    rotated: tuple[PartnerApplication, User, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Revoke the previous secret once client authentication has passed,
    before the token is saved."""
    application, owner, _ = rotated
    authenticate = PartnerOAuth2Validator.authenticate_client

    def racing(self: PartnerOAuth2Validator, request: Any, *a: Any, **k: Any) -> bool:
        passed = authenticate(self, request, *a, **k)
        if passed:
            revoke_previous_client_secret(actor=owner, client_id=application.client_id)
        return passed

    monkeypatch.setattr(PartnerOAuth2Validator, "authenticate_client", racing)


@pytest.mark.usefixtures("revoke_after_authentication")
def test_a_previous_secret_revoked_mid_request_gets_no_token(
    rotated: tuple[PartnerApplication, User, str],
) -> None:
    application, _, _ = rotated

    response = _token(application, OLD)

    assert response.status_code == 401, response.content
    assert response.json()["error"] == "invalid_client"
    assert "access_token" not in response.json()
    assert not AccessToken.objects.filter(application=application).exists()
