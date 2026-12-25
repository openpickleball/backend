"""A provider signup for a provider account another Account already
holds gets one fixed 400, never a server error (#176, ADR 0151).

A second pending signup for the same provider account, or one connected
to another Account before the signup is sent, used to hit the unique
constraint on (provider, uid) and answer 500, leaving the pending signup
in the session. Made-up data only.
"""

import json
from typing import Any

import pytest
from allauth.socialaccount.models import SocialAccount
from django.contrib.auth import get_user_model

from apps.accounts.models import AgreementAcceptance
from apps.accounts.tests.factories import UserFactory
from apps.accounts.tests.headless import BROWSER, SIGNUP_DETAILS, HeadlessSession
from apps.accounts.tests.social import PROVIDER_UID, provider_login
from apps.audit.models import AuditAction, AuditEvent
from apps.players.models import SignupHold

pytestmark = pytest.mark.django_db

EMAIL = "taken.uid@example.org"


def _pending() -> HeadlessSession:
    session = HeadlessSession(BROWSER)
    provider_login(session, email=EMAIL, verified=True)
    assert "socialaccount_sociallogin" in session.client.session
    return session


def _signup(session: HeadlessSession) -> Any:
    return session.post("auth/provider/signup", {"email": EMAIL, **SIGNUP_DETAILS})


def _refused(session: HeadlessSession, response: Any, other: Any) -> None:
    assert response.status_code == 400, response
    body = response.json()
    assert [error["code"] for error in body["errors"]] == ["connected_other"]
    text = json.dumps(body)
    assert EMAIL not in text
    assert str(PROVIDER_UID) not in text
    assert list(get_user_model().objects.values_list("pk", flat=True)) == [other.pk]
    assert not SignupHold.objects.exists()
    assert not AgreementAcceptance.objects.exclude(account=other).exists()
    assert not AuditEvent.objects.filter(action=AuditAction.SOCIAL_SIGNUP).exists()
    assert "socialaccount_sociallogin" not in session.client.session


def test_a_provider_account_connected_before_the_signup_is_refused() -> None:
    session = _pending()
    other = UserFactory.create(email="other.holder@example.org")
    SocialAccount.objects.create(user=other, provider="dummy", uid=str(PROVIDER_UID))

    response = _signup(session)

    _refused(session, response, other)
    assert SocialAccount.objects.get().user_id == other.pk


def test_a_provider_account_inserted_at_the_same_time_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = _pending()
    other = UserFactory.create(email="other.holder@example.org")
    original = SocialAccount.save

    def raced_save(self: Any, *args: Any, **kwargs: Any) -> None:
        if self._state.adding and self.user_id != other.pk:
            # Another signup's row lands between the check and this insert.
            SocialAccount.objects.bulk_create(
                [SocialAccount(user=other, provider=self.provider, uid=self.uid)]
            )
        original(self, *args, **kwargs)

    monkeypatch.setattr(SocialAccount, "save", raced_save)

    response = _signup(session)

    _refused(session, response, other)
