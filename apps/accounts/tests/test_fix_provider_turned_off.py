"""A provider turned off again breaks nobody (#177, ADR 0151).

allauth looks a connected provider account's provider up in the settings
to list or disconnect it, and a pending provider signup's too. With the
provider turned off (or, for a pending signup, its client id changed)
each of those requests was a 500. Made-up data only.
"""

import json
from collections.abc import Iterator
from typing import Any

import pytest
from allauth.account.models import EmailAddress
from allauth.socialaccount.models import SocialAccount
from allauth.socialaccount.signals import social_account_removed

from apps.accounts.tests.factories import UserFactory
from apps.accounts.tests.headless import (
    BROWSER,
    PASSWORD,
    SIGNUP_DETAILS,
    HeadlessSession,
)
from apps.accounts.tests.social import PROVIDER_UID, pending_flow, provider_login
from apps.audit.models import AuditAction, AuditEvent

pytestmark = pytest.mark.django_db

EMAIL = "still.connected@example.org"
UID = "made-up-uid-5150"
# A provider with no credentials in the settings, and one no installed app
# provides.
TURNED_OFF = [("google", "Google"), ("examplecorp", "Examplecorp")]
turned_off = pytest.mark.parametrize(
    ("provider", "name"), TURNED_OFF, ids=["google", "not-installed"]
)


def _account(*providers: str, password: bool = True) -> Any:
    account = UserFactory.create(email=EMAIL, password=PASSWORD)
    if not password:
        account.set_unusable_password()
        account.save()
    EmailAddress.objects.create(user=account, email=EMAIL, primary=True, verified=True)
    for provider in providers:
        SocialAccount.objects.create(user=account, provider=provider, uid=UID)
    return account


def _signed_in(*, reauthenticated: bool = True) -> HeadlessSession:
    session = HeadlessSession(BROWSER)
    assert session.login(EMAIL).status_code == 200
    if reauthenticated:
        assert session.reauthenticate().status_code == 200
    return session


def _disconnect(session: HeadlessSession, provider: str) -> Any:
    return session.delete_json(
        "account/providers", {"provider": provider, "account": UID}
    )


def _disconnects() -> list[AuditEvent]:
    return list(AuditEvent.objects.filter(action=AuditAction.SOCIAL_DISCONNECT))


def _listed(provider: str, name: str) -> dict[str, Any]:
    return {
        "uid": UID,
        "provider": {"id": provider, "name": name, "flows": []},
        "display": name,
    }


@pytest.fixture
def removed() -> Iterator[list[str]]:
    """The provider of each ``social_account_removed`` signal sent."""
    seen: list[str] = []

    def receive(sender: object, socialaccount: Any, **kwargs: Any) -> None:
        seen.append(socialaccount.provider)

    social_account_removed.connect(receive)
    yield seen
    social_account_removed.disconnect(receive)


@turned_off
def test_a_connected_account_is_still_listed(provider: str, name: str) -> None:
    _account(provider)
    session = _signed_in(reauthenticated=False)

    response = session.get("account/providers")

    assert response.status_code == 200
    assert response.json()["data"] == [_listed(provider, name)]


@turned_off
def test_it_is_disconnected_after_a_reauthentication(
    provider: str, name: str, removed: list[str]
) -> None:
    account = _account(provider)
    session = _signed_in()

    response = _disconnect(session, provider)

    assert response.status_code == 200, response.json()
    assert response.json()["data"] == []
    assert not SocialAccount.objects.exists()
    assert removed == [provider]
    [event] = _disconnects()
    assert event.actor_user_id == account.pk
    assert event.after == {"provider": provider}
    assert UID not in json.dumps([event.before, event.after, event.reason])


@turned_off
def test_a_disconnect_without_a_reauthentication_changes_nothing(
    provider: str, name: str, removed: list[str]
) -> None:
    _account(provider)
    session = _signed_in(reauthenticated=False)

    response = _disconnect(session, provider)

    assert response.status_code == 401
    assert response.json()["meta"]["is_authenticated"] is True
    assert SocialAccount.objects.filter(provider=provider).exists()
    assert removed == []
    assert _disconnects() == []


def test_disconnecting_another_provider_still_lists_the_turned_off_one() -> None:
    _account("google", "dummy")
    session = _signed_in()

    response = _disconnect(session, "dummy")

    assert response.status_code == 200, response.json()
    assert response.json()["data"] == [_listed("google", "Google")]


@turned_off
def test_the_last_way_to_sign_in_is_still_refused(provider: str, name: str) -> None:
    account = _account(provider, password=False)
    session = HeadlessSession(BROWSER)
    session.client.force_login(account)

    response = _disconnect(session, provider)

    assert response.status_code == 400
    assert response.json()["errors"][0]["code"] == "no_password"
    assert SocialAccount.objects.filter(provider=provider).exists()
    assert _disconnects() == []


def _pending_with(provider: str) -> HeadlessSession:
    """A session whose pending provider signup came from ``provider``, with
    a client id the settings no longer hold."""
    session = HeadlessSession(BROWSER)
    provider_login(session, uid=PROVIDER_UID, email=EMAIL, verified=True)
    flow = pending_flow(session)
    assert flow is not None
    assert flow["id"] == "provider_signup"
    stored = session.client.session
    pending = stored["socialaccount_sociallogin"]
    pending["provider"] = {"id": provider, "app.client_id": "made-up-old-client"}
    pending["account"]["provider"] = provider
    stored["socialaccount_sociallogin"] = pending
    stored.save()
    return session


@pytest.mark.parametrize("change", ["google-off", "not-installed", "client-id"])
def test_a_pending_signup_gets_ordinary_answers(settings: Any, change: str) -> None:
    session = _pending_with("examplecorp" if change == "not-installed" else "google")
    if change == "client-id":
        app = {"client_id": "made-up-new-client", "secret": "made-up", "key": ""}
        settings.SOCIALACCOUNT_PROVIDERS = {"dummy": {}, "google": {"APPS": [app]}}

    status = session.get("auth/session")
    signup = session.post("auth/provider/signup", {"email": EMAIL, **SIGNUP_DETAILS})

    assert status.status_code == 401
    assert status.json()["meta"]["is_authenticated"] is False
    assert not [f for f in status.json()["data"]["flows"] if f.get("is_pending")]
    assert signup.status_code == 409
    assert not UserFactory._meta.model.objects.exists()
