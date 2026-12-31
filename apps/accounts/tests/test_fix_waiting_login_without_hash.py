"""A login that waits for a code, has no password hash, and whose Account
is gone reads as signed out (#974).

allauth keeps a hash of the password in a waiting login since 65.23. One
stored before that has none, and an Account that is gone has none either,
so allauth finds the two equal and keeps the login. Made-up data only.
"""

import pytest
from allauth.account.internal.stagekit import LOGIN_SESSION_KEY
from django.contrib.auth import get_user_model

from apps.accounts.tests.factories import enroll_totp
from apps.accounts.tests.headless import APP, BROWSER, HeadlessSession
from apps.accounts.tests.passkey_flows import verified_account

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("base", [BROWSER, APP], ids=["browser", "app"])
def test_a_login_with_no_hash_whose_account_is_gone_reads_as_signed_out(
    base: str,
) -> None:
    account = verified_account()
    enroll_totp(account)
    session = HeadlessSession(base)
    assert session.login(account.email).status_code == 401
    store = session.store()
    del store[LOGIN_SESSION_KEY]["user_auth_hash"]
    store.save()
    get_user_model().objects.filter(pk=account.pk).delete()

    # The second answer comes from the session the first one saved.
    for _ in range(2):
        response = session.get("auth/session")

        assert response.status_code == 401, response.content
        flows = response.json()["data"]["flows"]
        assert not any(flow.get("is_pending") for flow in flows)
        assert LOGIN_SESSION_KEY not in session.store()
