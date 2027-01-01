"""A waiting sign-up whose password changed answers with the same cookies
as one with a taken address (#974).

The browser client's answer sets the session cookie when the session was
changed, so the read that settles the login must not change it. Made-up
data only.
"""

import pytest
from allauth.account.internal.stagekit import LOGIN_SESSION_KEY
from django.contrib.auth import get_user_model

from apps.accounts.tests.headless import BROWSER, NEW_PASSWORD, HeadlessSession
from apps.accounts.tests.passkey_flows import verified_account

pytestmark = pytest.mark.django_db

EMAIL = "same.cookies@example.org"


@pytest.mark.parametrize("gone", [False, True], ids=["changed", "gone"])
def test_the_answer_sets_the_same_cookies_as_a_taken_address(gone: bool) -> None:
    session, taken = HeadlessSession(BROWSER), HeadlessSession(BROWSER)
    assert taken.signup(verified_account().email).status_code == 401
    assert session.signup(EMAIL).status_code == 401
    assert session.store()[LOGIN_SESSION_KEY]["user_pk"] is not None
    account = get_user_model().objects.get(email=EMAIL)
    if gone:
        account.delete()
    else:
        account.set_password(NEW_PASSWORD)
        account.save()

    for _ in range(2):
        answer = session.get("auth/session")
        expected = taken.get("auth/session")

        assert answer.status_code == expected.status_code == 401
        assert answer.json()["data"] == expected.json()["data"]
        assert sorted(answer.cookies) == sorted(expected.cookies)
        assert sorted(answer.headers) == sorted(expected.headers)
