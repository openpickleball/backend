"""A client whose login waits at the MFA step, and whose Account is gone,
reads as signed out, not as a server error (#882).

allauth lists the flows in every signed-out answer, so any operation that
lists them has to cope, not only the session one. The answer must not say
that an Account was deleted. Made-up data only.
"""

import pytest
from allauth.account.internal.stagekit import LOGIN_SESSION_KEY
from django.contrib.auth import get_user_model

from apps.accounts.tests.factories import enroll_totp
from apps.accounts.tests.headless import APP, BROWSER, HeadlessSession
from apps.accounts.tests.passkey_flows import verified_account

pytestmark = pytest.mark.django_db


@pytest.fixture(params=[BROWSER, APP], ids=["browser", "app"])
def base(request: pytest.FixtureRequest) -> str:
    return str(request.param)


@pytest.mark.parametrize("path", ["auth/session", "account/email"])
def test_a_waiting_login_whose_account_is_gone_reads_as_signed_out(
    base: str, path: str
) -> None:
    account = verified_account()
    enroll_totp(account)
    session = HeadlessSession(base)
    assert session.login(account.email).status_code == 401
    assert LOGIN_SESSION_KEY in session.store()
    get_user_model().objects.filter(pk=account.pk).delete()
    never_signed_in = HeadlessSession(base).get(path)
    assert never_signed_in.status_code == 401

    # The second answer comes from the session the first one saved.
    for _ in range(2):
        response = session.get(path)

        assert response.status_code == 401
        data = response.json()["data"]
        assert not any(flow.get("is_pending") for flow in data["flows"])
        assert data == never_signed_in.json()["data"]
        assert LOGIN_SESSION_KEY not in session.store()
