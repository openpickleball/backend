"""A provider's own ``EMAIL_AUTHENTICATION`` setting never turns on sign
in by address (#176, ADR 0151).

allauth lets a provider's settings, or an app's, turn sign in by email
on despite the global setting, and then matches any EmailAddress row,
not ``get_by_natural_key``, and wipes the Account's password. OPEN's
adapter refuses both. Made-up data only.
"""

from typing import Any

import pytest
from allauth.account.models import EmailAddress
from allauth.socialaccount.models import SocialAccount

from apps.accounts.tests.factories import UserFactory
from apps.accounts.tests.headless import BROWSER, PASSWORD, HeadlessSession
from apps.accounts.tests.social import pending_flow, provider_login

pytestmark = pytest.mark.django_db

EMAIL = "email.sign.in@example.org"


def test_a_provider_with_email_authentication_still_never_signs_in_by_address(
    settings: Any,
) -> None:
    settings.SOCIALACCOUNT_PROVIDERS = {
        "dummy": {
            "EMAIL_AUTHENTICATION": True,
            "EMAIL_AUTHENTICATION_AUTO_CONNECT": True,
        }
    }
    account = UserFactory.create(email=EMAIL, password=PASSWORD)
    EmailAddress.objects.create(user=account, email=EMAIL, primary=True, verified=True)
    session = HeadlessSession(BROWSER)

    provider_login(session, email=EMAIL, verified=True)

    assert session.get("auth/session").status_code != 200
    flow = pending_flow(session)
    assert flow is not None
    assert flow["id"] == "provider_signup"
    assert not SocialAccount.objects.exists()
    account.refresh_from_db()
    assert account.check_password(PASSWORD)


def test_the_adapter_refuses_sign_in_by_address() -> None:
    from apps.accounts.social_adapter import SocialAccountAdapter

    adapter = SocialAccountAdapter()
    login: Any = object()

    assert adapter.can_authenticate_by_email(login, EMAIL) is False
    assert adapter.authenticate_by_email(login) is None
