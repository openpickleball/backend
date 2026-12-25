"""An Account with no usable password and no MFA (from a provider signup)
has no way to reauthenticate (#176, decision 1, ADR 0151), so the changes
that need one are refused until it sets a password by reset. Made-up
data only.
"""

from typing import Any

import pytest
from allauth.account.models import EmailAddress
from allauth.socialaccount.models import SocialAccount
from django.contrib.auth import get_user_model

from apps.accounts.tests.factories import UserFactory
from apps.accounts.tests.headless import BROWSER, HeadlessSession, csrf_header
from apps.accounts.tests.social import PROVIDER_UID, provider_login

pytestmark = pytest.mark.django_db

EMAIL = "passwordless.player@example.org"
SECOND_UID = 5353


def _signed_in_passwordless() -> tuple[Any, HeadlessSession]:
    account = UserFactory.create(email=EMAIL)
    account.set_unusable_password()
    account.save()
    EmailAddress.objects.create(user=account, email=EMAIL, primary=True, verified=True)
    for uid in (PROVIDER_UID, SECOND_UID):
        SocialAccount.objects.create(user=account, provider="dummy", uid=str(uid))
    session = HeadlessSession(BROWSER)
    provider_login(session)
    me = session.get("auth/session").json()
    assert me["data"]["user"]["has_usable_password"] is False
    return account, session


def test_a_disconnect_gets_the_401_with_no_way_to_reauthenticate() -> None:
    account, session = _signed_in_passwordless()

    response = session.delete_json(
        "account/providers", {"provider": "dummy", "account": str(SECOND_UID)}
    )

    assert response.status_code == 401
    body = response.json()
    assert body["meta"]["is_authenticated"] is True
    flow_ids = {flow["id"] for flow in body["data"]["flows"]}
    assert "reauthenticate" not in flow_ids
    assert "mfa_reauthenticate" not in flow_ids
    assert SocialAccount.objects.filter(user=account).count() == 2


def test_account_deletion_is_refused_for_want_of_a_reauthentication() -> None:
    account, session = _signed_in_passwordless()

    response = session.client.delete(
        "/api/v1/accounts/me", headers=csrf_header(session.client)
    )

    assert response.status_code == 403
    assert response.json()["code"] == "reauthentication_required"
    assert get_user_model().objects.filter(pk=account.pk, is_active=True).exists()
