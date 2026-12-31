"""A provider callback with Valkey down goes back to the web app (#933).

The callback is a page load, so it answers with a redirect, as at its rate
limit: the web app shows a page, and a 503 would show JSON. The provider is
asked nothing. Made-up data only.
"""

from typing import Any

import pytest
from allauth.account.models import EmailAddress
from allauth.socialaccount.models import SocialAccount
from django.conf import settings as django_settings

from apps.accounts.tests.factories import UserFactory
from apps.accounts.tests.google import GOOGLE_SUB, come_back, start, turn_google_on
from apps.accounts.tests.headless import BROWSER, HeadlessSession
from config.tests.broken_cache import FAULTS, Fault, broken_cache

pytestmark = pytest.mark.django_db

EMAIL = "callback.player@example.org"


@pytest.mark.parametrize("fault", FAULTS)
def test_a_callback_goes_back_and_asks_the_provider_nothing(
    fault: Fault,
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    google = turn_google_on(settings, monkeypatch)
    account = UserFactory.create(email=EMAIL)
    EmailAddress.objects.create(user=account, email=EMAIL, primary=True, verified=True)
    SocialAccount.objects.create(user=account, provider="google", uid=GOOGLE_SUB)
    session = HeadlessSession(BROWSER)
    session.client.raise_request_exception = False
    state = start(session)["state"]

    with broken_cache(fault, settings, monkeypatch):
        response = come_back(session, state)

    assert response.status_code == 302
    assert response["Location"] == (
        f"{django_settings.FRONTEND_URL}/account/provider/callback?error=unknown"
    )
    assert google.received == []
    assert session.get("auth/session").status_code == 401
    assert len([r for r in caplog.records if r.name == "config.unavailable"]) == 1

    # Its state was not used: the same callback works once Valkey is back.
    come_back(session, state)
    assert session.get("auth/session").status_code == 200
