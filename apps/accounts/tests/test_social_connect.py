"""Connecting and disconnecting a provider account (#176, ADR 0151).

Both need a recent reauthentication, both are audited with the provider
id only, and a disconnect never removes the last way to sign in. An
Account with no usable password and no MFA has no way to reauthenticate,
so it does neither until it sets a password (decision 1). Made-up data
only.
"""

import json
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from allauth.account.models import EmailAddress
from allauth.socialaccount.models import SocialAccount

from apps.accounts.tests.factories import UserFactory
from apps.accounts.tests.headless import BROWSER, PASSWORD, HeadlessSession
from apps.accounts.tests.social import (
    CALLBACK_URL,
    PROVIDER_UID,
    provider_answers,
    provider_login,
    redirect_to_provider,
)
from apps.audit.models import AuditAction, AuditEvent

pytestmark = pytest.mark.django_db

EMAIL = "connecting.player@example.org"
OTHER_UID = 777


def _account(email: str = EMAIL, *, password: bool = True) -> Any:
    account = UserFactory.create(email=email, password=PASSWORD)
    if not password:
        account.set_unusable_password()
        account.save()
    EmailAddress.objects.create(user=account, email=email, primary=True, verified=True)
    return account


def _signed_in(account: Any, *, reauthenticated: bool = True) -> HeadlessSession:
    session = HeadlessSession(BROWSER)
    assert session.login(account.email).status_code == 200
    if reauthenticated:
        assert session.reauthenticate().status_code == 200
    return session


def _query(response: Any) -> dict[str, list[str]]:
    assert response.status_code == 302, response
    return parse_qs(urlsplit(response["Location"]).query)


def _events(action: AuditAction) -> list[AuditEvent]:
    return list(AuditEvent.objects.filter(action=action).order_by("pk"))


def _no_uid_or_email(event: AuditEvent) -> None:
    text = json.dumps([event.before, event.after, event.reason])
    assert str(PROVIDER_UID) not in text
    assert str(OTHER_UID) not in text
    assert "@" not in text


def test_connect_after_a_reauthentication_connects_and_is_audited() -> None:
    account = _account()
    session = _signed_in(account)

    response = provider_login(session, process="connect")

    assert response.status_code == 302
    assert "error" not in _query(response)
    assert urlsplit(response["Location"]).path == CALLBACK_URL
    social = SocialAccount.objects.get(user=account)
    assert social.uid == str(PROVIDER_UID)
    assert social.extra_data == {}
    [event] = _events(AuditAction.SOCIAL_CONNECT)
    assert event.actor_user_id == account.pk
    assert event.target_object_id == str(account.pk)
    assert event.after == {"provider": "dummy"}
    _no_uid_or_email(event)


def test_connect_without_a_reauthentication_never_reaches_the_provider() -> None:
    account = _account()
    session = _signed_in(account, reauthenticated=False)

    response = redirect_to_provider(session, process="connect")

    query = _query(response)
    assert query["error"] == ["reauthentication_required"]
    assert query["error_process"] == ["connect"]
    assert urlsplit(response["Location"]).path == CALLBACK_URL
    assert "socialaccount_states" not in session.client.session
    assert not SocialAccount.objects.exists()
    assert not _events(AuditAction.SOCIAL_CONNECT)


def test_connect_refuses_an_unsafe_callback_url_before_reauthentication() -> None:
    account = _account()
    session = _signed_in(account, reauthenticated=False)

    response = redirect_to_provider(
        session, process="connect", callback_url="https://evil.example.org/"
    )

    assert response.status_code == 302
    assert "evil" not in response["Location"]


def test_a_passwordless_account_cannot_connect() -> None:
    account = _account(password=False)
    social = SocialAccount.objects.create(
        user=account, provider="dummy", uid=str(PROVIDER_UID)
    )
    session = HeadlessSession(BROWSER)
    provider_login(session)
    me = session.get("auth/session").json()
    assert me["data"]["user"]["has_usable_password"] is False

    response = redirect_to_provider(session, process="connect")

    assert _query(response)["error"] == ["reauthentication_required"]
    assert list(SocialAccount.objects.filter(user=account)) == [social]


def test_a_provider_account_another_account_holds_is_refused() -> None:
    other = _account("other.holder@example.org")
    SocialAccount.objects.create(user=other, provider="dummy", uid=str(PROVIDER_UID))
    account = _account()
    session = _signed_in(account)

    response = provider_login(session, process="connect")

    assert _query(response)["error"] == ["connected_other"]
    assert not SocialAccount.objects.filter(user=account).exists()
    assert SocialAccount.objects.get(uid=str(PROVIDER_UID)).user_id == other.pk
    assert not _events(AuditAction.SOCIAL_CONNECT)


def test_signed_out_connect_signs_nobody_in() -> None:
    _account()
    session = HeadlessSession(BROWSER)

    started = redirect_to_provider(session, process="connect")
    if started.status_code == 302 and "state=" in started["Location"]:
        provider_answers(session, started["Location"])

    assert session.get("auth/session").status_code != 200
    assert not SocialAccount.objects.exists()


def _disconnect(session: HeadlessSession, uid: int = PROVIDER_UID) -> Any:
    return session.delete_json(
        "account/providers", {"provider": "dummy", "account": str(uid)}
    )


def test_disconnect_after_a_reauthentication_is_audited() -> None:
    account = _account()
    SocialAccount.objects.create(user=account, provider="dummy", uid=str(PROVIDER_UID))
    session = _signed_in(account)

    response = _disconnect(session)

    assert response.status_code == 200, response.json()
    assert response.json()["data"] == []
    assert not SocialAccount.objects.exists()
    [event] = _events(AuditAction.SOCIAL_DISCONNECT)
    assert event.actor_user_id == account.pk
    assert event.after == {"provider": "dummy"}
    _no_uid_or_email(event)


def test_disconnect_without_a_reauthentication_changes_nothing() -> None:
    account = _account()
    SocialAccount.objects.create(user=account, provider="dummy", uid=str(PROVIDER_UID))
    session = _signed_in(account, reauthenticated=False)

    response = _disconnect(session)

    assert response.status_code == 401
    assert response.json()["meta"]["is_authenticated"] is True
    assert SocialAccount.objects.filter(user=account).exists()
    assert not _events(AuditAction.SOCIAL_DISCONNECT)


def test_the_last_way_to_sign_in_is_never_disconnected() -> None:
    account = _account(password=False)
    SocialAccount.objects.create(user=account, provider="dummy", uid=str(PROVIDER_UID))
    session = HeadlessSession(BROWSER)
    provider_login(session)

    response = _disconnect(session)

    assert response.status_code in (400, 401)
    assert SocialAccount.objects.filter(user=account).exists()
    assert not _events(AuditAction.SOCIAL_DISCONNECT)


def test_another_accounts_provider_account_is_not_found() -> None:
    other = _account("other.holder@example.org")
    SocialAccount.objects.create(user=other, provider="dummy", uid=str(OTHER_UID))
    account = _account()
    session = _signed_in(account)

    response = _disconnect(session, uid=OTHER_UID)

    assert response.status_code == 400
    assert response.json()["errors"][0]["code"] == "account_not_found"
    assert SocialAccount.objects.filter(user=other).exists()


def test_the_provider_list_shows_only_the_players_own() -> None:
    other = _account("other.holder@example.org")
    SocialAccount.objects.create(user=other, provider="dummy", uid=str(OTHER_UID))
    account = _account()
    SocialAccount.objects.create(user=account, provider="dummy", uid=str(PROVIDER_UID))
    session = _signed_in(account, reauthenticated=False)

    response = session.get("account/providers")

    assert response.status_code == 200
    assert [item["uid"] for item in response.json()["data"]] == [str(PROVIDER_UID)]


def test_a_reauthentication_that_lapsed_at_the_provider_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    account = _account()
    session = _signed_in(account)
    started = redirect_to_provider(session, process="connect")
    assert "state=" in started["Location"]
    # The reauthentication runs out while the player is at the provider.
    monkeypatch.setattr(
        "allauth.account.internal.flows.reauthentication.did_recently_reauthenticate",
        lambda request: False,
    )

    response = provider_answers(session, started["Location"])

    assert _query(response)["error"] == ["reauthentication_required"]
    assert not SocialAccount.objects.exists()
    assert not _events(AuditAction.SOCIAL_CONNECT)


def test_a_connect_to_an_account_no_longer_active_is_refused() -> None:
    from allauth.socialaccount.models import SocialLogin
    from django.core.exceptions import PermissionDenied
    from django.test import RequestFactory

    from apps.accounts.social_adapter import SocialAccountAdapter

    account = _account()
    request = RequestFactory().get("/")
    request.user = account  # loaded before a deletion cleared the Account
    type(account).objects.filter(pk=account.pk).update(is_active=False)
    login = SocialLogin(account=SocialAccount(provider="dummy", uid="1"))
    login.state = {"process": "connect"}

    with pytest.raises(PermissionDenied):
        SocialAccountAdapter().pre_social_login(request, login)
