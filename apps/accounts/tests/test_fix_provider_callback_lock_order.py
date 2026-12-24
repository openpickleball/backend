"""A provider callback locks the signed-in Account before its session row
(#177, ADR 0151).

allauth saves the session (the login's state is used) before it asks the
provider for a token, and a connect locked the Account only after that. A
password change locks the Account, then deletes the other sessions' rows,
so the two could wait on each other, and the database ended one of them
with an error: a 500. Made-up data only.
"""

import threading
from typing import Any

import pytest
import requests
from allauth.account.models import EmailAddress
from allauth.socialaccount.models import SocialAccount
from django.contrib.sessions.models import Session
from django.db import connection
from django.test.utils import CaptureQueriesContext

from apps.accounts import session_views, social_adapter
from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.accounts.tests.google import (
    GOOGLE_SUB,
    FakeGoogle,
    come_back,
    start,
    turn_google_on,
)
from apps.accounts.tests.headless import (
    BROWSER,
    NEW_PASSWORD,
    PASSWORD,
    HeadlessSession,
)
from apps.partners.tests.admin_overlap import in_thread, waits_on_a_lock

EMAIL = "two.devices@example.org"
ACCOUNT_TABLE = f'"{User._meta.db_table}"'
SESSION_TABLE = f'"{Session._meta.db_table}"'


@pytest.fixture
def fake_google(settings: Any, monkeypatch: pytest.MonkeyPatch) -> FakeGoogle:
    return turn_google_on(settings, monkeypatch)


def _account() -> User:
    account: User = UserFactory.create(email=EMAIL, password=PASSWORD)
    EmailAddress.objects.create(user=account, email=EMAIL, primary=True, verified=True)
    return account


def _signed_in() -> HeadlessSession:
    session = HeadlessSession(BROWSER)
    assert session.login(EMAIL).status_code == 200
    assert session.reauthenticate().status_code == 200
    return session


def _locks_and_writes(queries: CaptureQueriesContext) -> tuple[list[int], list[int]]:
    """Where the Account's locks and the session row's writes come in the
    order of ``queries``."""
    sql = [query["sql"] for query in queries.captured_queries]
    locks = [
        index
        for index, text in enumerate(sql)
        if f"FROM {ACCOUNT_TABLE}" in text and "FOR UPDATE" in text
    ]
    writes = [
        index
        for index, text in enumerate(sql)
        if SESSION_TABLE in text and text.startswith(("UPDATE", "INSERT", "DELETE"))
    ]
    return locks, writes


@pytest.mark.django_db
@pytest.mark.usefixtures("fake_google")
def test_a_connect_locks_the_account_before_the_session() -> None:
    account = _account()
    session = _signed_in()
    state = start(session, process="connect")["state"]

    with CaptureQueriesContext(connection) as queries:
        response = come_back(session, state)

    assert response.status_code == 302
    assert SocialAccount.objects.filter(user=account).exists()
    locks, writes = _locks_and_writes(queries)
    assert locks
    assert writes
    assert locks[0] < writes[0]


@pytest.mark.django_db
@pytest.mark.usefixtures("fake_google")
def test_a_signed_out_callback_locks_no_account_before_the_session() -> None:
    account = _account()
    SocialAccount.objects.create(user=account, provider="google", uid=GOOGLE_SUB)
    session = HeadlessSession(BROWSER)
    state = start(session)["state"]

    with CaptureQueriesContext(connection) as queries:
        come_back(session, state)

    # Read before the next request, which clears the connection's log.
    locks, writes = _locks_and_writes(queries)
    assert session.get("auth/session").status_code == 200
    assert writes[0] < locks[0]


@pytest.mark.django_db(transaction=True)
def test_a_password_change_during_a_connect_deadlocks_with_nothing(
    fake_google: FakeGoogle, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The audit log refuses the truncate that ends this test.
    monkeypatch.setattr(social_adapter, "record_event", lambda **kwargs: None)
    monkeypatch.setattr(session_views, "record_event", lambda **kwargs: None)
    account = _account()
    connecting = _signed_in()
    other_device = _signed_in()
    state = start(connecting, process="connect")["state"]
    changed: list[object] = []
    changing: list[threading.Thread] = []
    waited: list[object] = []
    answer = fake_google.request

    def change_password() -> int:
        passwords = {"current_password": PASSWORD, "new_password": NEW_PASSWORD}
        return int(other_device.post("account/password/change", passwords).status_code)

    def answer_meanwhile(
        session: requests.Session, method: str, url: str, **kwargs: Any
    ) -> requests.Response:
        """Google's answer, once the other device's change waits on a lock
        the callback holds."""
        changing.append(in_thread(change_password, changed))
        # On its own connection: a transaction sees one snapshot of what the
        # others wait on.
        in_thread(waits_on_a_lock, waited).join(30)
        return answer(session, method, url, **kwargs)

    monkeypatch.setattr(fake_google, "request", answer_meanwhile)
    connected: list[object] = []

    in_thread(lambda: come_back(connecting, state).status_code, connected).join(30)
    changing[0].join(30)

    assert waited == [True]
    assert changed == [200]
    # The change ends the connecting session once the callback commits:
    # Django answers 400 when that comes before the session's last save.
    assert connected in ([302], [400])
    assert SocialAccount.objects.filter(user=account).exists()
    account.refresh_from_db()
    assert account.check_password(NEW_PASSWORD)
