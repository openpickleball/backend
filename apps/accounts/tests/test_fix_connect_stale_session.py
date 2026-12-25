"""A connect callback refuses a session that ended or whose password
changed after the request loaded it (#176, ADR 0151).

The request's user is read before the connect takes the Account lock.
A password reset (which ends every session) that commits in between
must still stop the connect: under the lock, the session must still
exist and its auth hash must match the Account read again. Made-up data
only.
"""

from importlib import import_module
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from allauth.account.models import EmailAddress
from allauth.socialaccount.models import SocialAccount
from django.conf import settings
from django.contrib.auth.hashers import make_password

from apps.accounts import social_adapter
from apps.accounts.tests.factories import UserFactory
from apps.accounts.tests.headless import BROWSER, PASSWORD, HeadlessSession
from apps.accounts.tests.social import provider_answers, redirect_to_provider
from apps.audit.models import AuditAction, AuditEvent

pytestmark = pytest.mark.django_db

EMAIL = "stale.session@example.org"


def _started_connect() -> tuple[Any, HeadlessSession, str]:
    account = UserFactory.create(email=EMAIL, password=PASSWORD)
    EmailAddress.objects.create(user=account, email=EMAIL, primary=True, verified=True)
    session = HeadlessSession(BROWSER)
    assert session.login(EMAIL).status_code == 200
    assert session.reauthenticate().status_code == 200
    started = redirect_to_provider(session, process="connect")
    assert "state=" in started["Location"]
    return account, session, started["Location"]


def _before_the_lock(monkeypatch: pytest.MonkeyPatch, change: Any) -> None:
    """Run ``change()`` after the request loaded its user, before the
    connect's Account lock."""
    lock_account = social_adapter.lock_account

    def changed_then_locked(pk: int) -> None:
        change()
        lock_account(pk)

    monkeypatch.setattr(social_adapter, "lock_account", changed_then_locked)


def _refused(response: Any) -> None:
    assert response.status_code == 302, response
    query = parse_qs(urlsplit(response["Location"]).query)
    assert query.get("error") == ["permission_denied"]
    assert not SocialAccount.objects.exists()
    assert not AuditEvent.objects.filter(action=AuditAction.SOCIAL_CONNECT).exists()


def test_a_password_changed_meanwhile_refuses_the_connect(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    account, session, location = _started_connect()
    _before_the_lock(
        monkeypatch,
        lambda: (
            type(account)
            .objects.filter(pk=account.pk)
            .update(password=make_password("another-made-up-Passw0rd-3"))
        ),
    )

    _refused(provider_answers(session, location))


def test_a_session_ended_meanwhile_refuses_the_connect(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _account, session, location = _started_connect()
    key = session.client.session.session_key
    store = import_module(settings.SESSION_ENGINE).SessionStore

    _before_the_lock(monkeypatch, lambda: store().delete(key))

    response = provider_answers(session, location)

    # Django's session middleware answers 400 when the request's session
    # was deleted before it completed; either way nothing is connected.
    assert response.status_code in (302, 400)
    assert not SocialAccount.objects.exists()
    assert not AuditEvent.objects.filter(action=AuditAction.SOCIAL_CONNECT).exists()
