"""One password reset key submitted twice at once resets one time (#768,
ADR 0151).

allauth checks the key before the reset locks the Account. A second
submit that passed the check before the first committed then set the
password again and disconnected the provider account the first kept. It
must answer like any used key and write nothing. Made-up data only.
"""

import threading
from collections.abc import Callable
from typing import Any

import pytest
from allauth.account.models import EmailAddress
from allauth.mfa.models import Authenticator
from allauth.socialaccount.models import SocialAccount
from allauth.usersessions.models import UserSession
from django.db import connection

from apps.accounts import session_views, social_adapter
from apps.accounts.tests.factories import UserFactory
from apps.accounts.tests.headless import (
    BROWSER,
    NEW_PASSWORD,
    RESET_PREFIX,
    HeadlessSession,
    key_from_link,
    link_in_last_mail,
)
from apps.accounts.tests.social import provider_login
from apps.audit.models import AuditEvent
from apps.partners.tests.admin_overlap import in_thread, waits_on_a_lock

EMAIL = "double.submit@example.org"
SECOND_PASSWORD = "third-made-up-Passw0rd-3"
UID = 5151


def _passwordless() -> Any:
    account = UserFactory.create(email=EMAIL)
    account.set_unusable_password()
    account.save()
    EmailAddress.objects.create(user=account, email=EMAIL, primary=True, verified=True)
    SocialAccount.objects.create(user=account, provider="dummy", uid=str(UID))
    return account


def _provider_session() -> HeadlessSession:
    session = HeadlessSession(BROWSER)
    provider_login(session, uid=UID)
    assert session.get("auth/session").status_code == 200
    return session


def _same_browser(session: HeadlessSession) -> HeadlessSession:
    """Another request of the same browser: its cookies, sent on their own."""
    copy = HeadlessSession(BROWSER)
    for name, morsel in session.client.cookies.items():
        copy.client.cookies[name] = morsel.value
    return copy


def _emailed_key(session: HeadlessSession) -> str:
    asked = session.post("auth/password/request", {"email": EMAIL})
    assert asked.status_code == 200
    return key_from_link(link_in_last_mail(RESET_PREFIX), RESET_PREFIX)


def _submit(session: HeadlessSession, key: str, password: str) -> Any:
    return session.post("auth/password/reset", {"key": key, "password": password})


def _refused(response: Any) -> None:
    assert response.status_code == 400
    codes = [error["code"] for error in response.json()["errors"]]
    assert codes == ["invalid_password_reset"]


def _stored(account: Any) -> dict[str, Any]:
    """Everything a reset can write for ``account``."""
    return {
        "password": type(account).objects.get(pk=account.pk).password,
        "providers": list(SocialAccount.objects.filter(user=account).values("uid")),
        "second_factors": list(Authenticator.objects.filter(user=account).values("pk")),
        "sessions": list(UserSession.objects.filter(user=account).values("pk")),
        "events": AuditEvent.objects.count(),
    }


def _before_the_account_lock(change: Callable[[], object]) -> Any:
    """Run ``change`` once, right before the first query that locks an
    Account row, so after the request's own first checks."""
    ran = False

    def wrapper(execute: Any, sql: Any, params: Any, many: Any, context: Any) -> Any:
        nonlocal ran
        locks = "FOR UPDATE" in str(sql) or "FOR NO KEY UPDATE" in str(sql)
        if not ran and locks and '"accounts_user"' in str(sql):
            ran = True
            change()
        return execute(sql, params, many, context)

    return connection.execute_wrapper(wrapper)


@pytest.mark.django_db
def test_a_key_used_before_the_lock_is_refused_and_writes_nothing() -> None:
    account = _passwordless()
    first = _provider_session()
    second = _same_browser(first)
    key = _emailed_key(first)
    after_the_first: list[dict[str, Any]] = []

    def complete_reset() -> None:
        assert _submit(first, key, NEW_PASSWORD).status_code == 401
        # What the player does next must survive the second submit too.
        _provider_session()
        Authenticator.objects.create(
            user=account,
            type=Authenticator.Type.WEBAUTHN,
            data={"name": "Phone", "credential": {}},
        )
        after_the_first.append(_stored(account))

    with _before_the_account_lock(complete_reset):
        response = _submit(second, key, SECOND_PASSWORD)

    assert after_the_first
    assert after_the_first[0]["providers"] == [{"uid": str(UID)}]
    assert _stored(account) == after_the_first[0]
    _refused(response)


@pytest.mark.django_db(transaction=True)
def test_the_second_of_two_overlapping_submits_waits_and_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    account = _passwordless()
    first = _provider_session()
    second = _same_browser(first)
    key = _emailed_key(first)
    # Pause the first submit once it holds the Account. Audit Events
    # cannot be deleted after the test, so none is recorded.
    reached = threading.Event()
    release = threading.Event()

    def paused(**kwargs: object) -> None:
        if not reached.is_set():
            reached.set()
            assert release.wait(timeout=20)

    monkeypatch.setattr(session_views, "record_event", paused)
    monkeypatch.setattr(social_adapter, "record_event", lambda **kwargs: None)
    answers: tuple[list[Any], list[Any]] = ([], [])

    resetting = in_thread(lambda: _submit(first, key, NEW_PASSWORD), answers[0])
    assert reached.wait(timeout=20)
    again = in_thread(lambda: _submit(second, key, SECOND_PASSWORD), answers[1])
    waited = waits_on_a_lock()
    release.set()
    resetting.join(timeout=30)
    again.join(timeout=30)

    assert waited
    assert [answer.status_code for answer in answers[0]] == [401]
    assert len(answers[1]) == 1
    _refused(answers[1][0])
    assert SocialAccount.objects.filter(user=account, uid=str(UID)).exists()
    stored = type(account).objects.get(pk=account.pk)
    assert stored.check_password(NEW_PASSWORD)
