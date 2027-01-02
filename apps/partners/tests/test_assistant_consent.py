"""An AI assistant asks the player every time (issue #943, ADR 0159).

A Link Consent that would let a platform skip the consent page never does
for an assistant. The check before the approval and the approval itself
each refuse alone. Approving still writes the consent, which the linked
apps list and the data export read. Made-up data only.
"""

from typing import Any

import pytest
from django.http import HttpRequest
from django.test import RequestFactory

from apps.audit.models import AuditAction, AuditEvent
from apps.partners import linking
from apps.partners.models import LinkConsent, LinkRequest
from apps.partners.scopes import ASSISTANT_RESOURCE
from apps.partners.tests.assistant_flow import SCOPE, Grant
from apps.partners.tests.factories import (
    LINKING_REDIRECT_URI,
    assistant_application,
    linking_application,
)
from apps.partners.tests.linking_flow import (
    STATE,
    approve,
    authorize_url,
    base,
    consent_handle,
    link_request,
    pkce,
    signed_in,
)
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db


def _agreed(application: Any, scope: str) -> tuple[Any, Any]:
    """A player's browser after it approved ``application`` once."""
    account = PlayerFactory.create().account
    browser = signed_in(account)
    page = browser.get(authorize_url(application, scope=scope))
    assert approve(browser, consent_handle(page)).status_code == 200
    assert LinkConsent.objects.get(account=account).scope == scope
    return account, browser


def _request() -> HttpRequest:
    return RequestFactory().get("/oauth/authorize/")


def test_an_assistant_gets_the_consent_page_again() -> None:
    application = assistant_application()
    _, browser = _agreed(application, SCOPE)

    for _ in range(2):
        page = browser.get(authorize_url(application, scope=SCOPE))
        assert approve(browser, consent_handle(page)).status_code == 200

    consents = [
        (event.after or {})["consent"]
        for event in AuditEvent.objects.filter(action=AuditAction.OAUTH_LINK_AUTHORIZE)
    ]
    assert consents == [linking.CONSENT_GIVEN] * 3


def test_a_platform_still_skips_the_page() -> None:
    application = linking_application()
    _, browser = _agreed(application, "profile:read")

    response = browser.get(authorize_url(application, scope="profile:read"))

    assert base(response["Location"]) == LINKING_REDIRECT_URI


def test_no_stored_consent_covers_an_assistant() -> None:
    application = assistant_application()
    account, _ = _agreed(application, SCOPE)

    assert not linking.consent_covers(account, application, [SCOPE])


def test_the_remembered_approval_refuses_an_assistant_by_itself() -> None:
    application = assistant_application()
    account, _ = _agreed(application, SCOPE)
    Grant.objects.all().delete()
    handle = linking.create_link_request(
        account=account,
        application=application,
        redirect_uri=LINKING_REDIRECT_URI,
        scopes=[SCOPE],
        state=STATE,
        code_challenge=pkce()[1],
        resource=ASSISTANT_RESOURCE,
    )

    assert linking.approve_remembered_link_request(_request(), account, handle) is None

    assert not Grant.objects.exists()
    # The request stays for the consent page.
    assert LinkRequest.objects.count() == 1


# What the consent page shows (openpickleball/frontend#1031).


@pytest.mark.parametrize("assistant", [True, False])
def test_the_consent_page_is_told_the_kind_and_the_return_address(
    assistant: bool,
) -> None:
    """Of the one address in this request, not of every registered one."""
    used = "https://assistant.example.com/used?made=up"
    addresses = f"{LINKING_REDIRECT_URI} {used}"
    application = (
        assistant_application(redirect_uris=addresses)
        if assistant
        else linking_application(redirect_uris=addresses)
    )
    browser = signed_in(PlayerFactory.create().account)
    page = browser.get(
        authorize_url(
            application,
            scope=SCOPE if assistant else "profile:read",
            redirect_uri=used,
        )
    )

    body = link_request(browser, consent_handle(page)).json()

    assert body["is_assistant"] is assistant
    assert body["redirect_uri"] == used
