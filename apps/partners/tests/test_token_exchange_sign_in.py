"""The MCP server's token exchange with tokens from the real sign-in (issue
#945, ADR 0189): authorize, the player's approval, and the code exchange, all
over HTTP. Nothing here makes a token's row by hand, so these fail if what the
sign-in stores and what the exchange asks for ever differ. Made-up data only.
"""

from typing import Any

import pytest
from django.test import Client

from apps.partners.models import AssistantApiToken
from apps.partners.scopes import ASSISTANT_RESOURCE
from apps.partners.tests import assistant_flow
from apps.partners.tests.exchange_flow import (
    AccessToken,
    exchange,
    player_account,
)
from apps.partners.tests.factories import (
    LINKING_REDIRECT_URI,
    assistant_application,
    linking_application,
)
from apps.partners.tests.linking_flow import (
    TOKEN_URL,
    approve,
    approved_code,
    authorize_url,
    basic_auth,
    consent_handle,
    pkce,
    query,
    signed_in,
)
from apps.partners.token_exchange import find_api_token, rotate_secret

pytestmark = pytest.mark.django_db


@pytest.fixture
def secret() -> str:
    return rotate_secret().raw


def _assert_bad_token(response: Any) -> None:
    assert response.status_code == 400
    assert response.json() == {
        "error": "invalid_request",
        "reason": "invalid_subject_token",
    }


def test_an_assistants_token_gives_an_api_token_until_it_is_refreshed(
    secret: str,
) -> None:
    application, account = assistant_application(), player_account()
    code, verifier = approved_code(signed_in(account), application, "players:read")
    signed = assistant_flow.exchange(application, code, verifier)
    assert signed.status_code == 200, signed.content
    first = signed.json()

    response = exchange(first["access_token"], secret)

    assert response.status_code == 200, response.content
    old_api_token = response.json()["access_token"]
    found = find_api_token(old_api_token)
    assert found is not None
    assert found.player_token.user == account
    assert found.player_token.application == application

    refreshed = assistant_flow.refresh(application, first["refresh_token"])

    assert refreshed.status_code == 200, refreshed.content
    assert find_api_token(old_api_token) is None
    _assert_bad_token(exchange(first["access_token"], secret))
    response = exchange(refreshed.json()["access_token"], secret)
    assert response.status_code == 200, response.content
    found = find_api_token(response.json()["access_token"])
    assert found is not None
    assert found.player_token.user == account


def test_a_platforms_token_that_names_the_mcp_server_is_refused(secret: str) -> None:
    """A platform may name any ``resource`` when it exchanges its code, and
    its token then carries it. So the address alone never proves an
    assistant."""
    application = linking_application()
    browser = signed_in(player_account())
    verifier, challenge = pkce()
    asked = browser.get(
        authorize_url(
            application, challenge, scope="profile:read", resource=ASSISTANT_RESOURCE
        )
    )
    approved = approve(browser, consent_handle(asked))
    assert approved.status_code == 200, approved.content
    signed = Client().post(
        TOKEN_URL,
        {
            "grant_type": "authorization_code",
            "code": query(approved.json()["redirect_to"])["code"][0],
            "redirect_uri": LINKING_REDIRECT_URI,
            "code_verifier": verifier,
            "resource": ASSISTANT_RESOURCE,
        },
        headers={"Authorization": basic_auth(application.client_id)},
    )
    assert signed.status_code == 200, signed.content
    assert AccessToken.objects.get().resource == [ASSISTANT_RESOURCE]

    _assert_bad_token(exchange(signed.json()["access_token"], secret))

    assert not AssistantApiToken.objects.exists()
