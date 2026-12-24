"""Ending a session from the list locks the Account first (#177, ADR 0151).

``SessionsView`` deleted the chosen session rows, and its Audit Event's
foreign key, checked at commit, locked the Account only then. A provider
callback from one of those sessions locks the Account, then saves its
session row, so the two could wait on each other, and the database ended
one of them with an error. Usually that was the callback, whose connect was
lost with ``error=unknown``; otherwise ending the session answered 500.
Made-up data only.
"""

import threading
from collections.abc import Iterator
from typing import Any

import pytest
from allauth.account.models import EmailAddress
from allauth.socialaccount.models import SocialAccount
from django.contrib.sessions.models import Session
from django.db import OperationalError, connection, transaction
from django.test.utils import CaptureQueriesContext

from apps.accounts import session_views, social_urls
from apps.accounts.models import User
from apps.accounts.sessions import end_sessions_by_player
from apps.accounts.social_adapter import lock_account
from apps.accounts.tests.factories import UserFactory
from apps.accounts.tests.google import FakeGoogle, come_back, start, turn_google_on
from apps.accounts.tests.headless import BROWSER, PASSWORD, HeadlessSession
from apps.audit.models import AuditAction, AuditEvent
from apps.partners.tests.admin_overlap import in_thread, waits_on_a_lock

EMAIL = "ended.device@example.org"
ACCOUNT_TABLE = f'"{User._meta.db_table}"'
SESSION_TABLE = f'"{Session._meta.db_table}"'
AUDIT_TABLE = f'"{AuditEvent._meta.db_table}"'


@pytest.fixture
def fake_google(settings: Any, monkeypatch: pytest.MonkeyPatch) -> FakeGoogle:
    return turn_google_on(settings, monkeypatch)


@pytest.fixture
def _audit_rows_removed(transactional_db: None) -> Iterator[None]:
    """Let a transactional test commit real Audit Events: their foreign key
    is the lock under test, and the table refuses the truncate that ends
    the test once it has a row. Runs before that truncate."""
    yield
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(f"ALTER TABLE {AUDIT_TABLE} DISABLE TRIGGER USER")
        cursor.execute(f"DELETE FROM {AUDIT_TABLE}")  # noqa: S608 - a fixed name
        cursor.execute(f"ALTER TABLE {AUDIT_TABLE} ENABLE TRIGGER USER")


def _account() -> User:
    account: User = UserFactory.create(email=EMAIL, password=PASSWORD)
    EmailAddress.objects.create(user=account, email=EMAIL, primary=True, verified=True)
    return account


def _signed_in() -> HeadlessSession:
    session = HeadlessSession(BROWSER)
    assert session.login(EMAIL).status_code == 200
    assert session.reauthenticate().status_code == 200
    return session


def _other_session_id(session: HeadlessSession) -> str:
    listed = session.get("auth/sessions").json()["data"]
    (other,) = [str(item["id"]) for item in listed if not item["is_current"]]
    return other


def _a_request_waits() -> bool:
    """Whether a request waits on a lock now, asked on another connection:
    inside a transaction the answer would not change."""
    answer: list[object] = []
    in_thread(lambda: waits_on_a_lock(timeout=0.2), answer).join(10)
    return answer == [True]


@pytest.mark.django_db
def test_ending_a_session_locks_the_account_before_the_session() -> None:
    _account()
    _signed_in()
    session = _signed_in()
    ended = _other_session_id(session)

    with CaptureQueriesContext(connection) as queries:
        response = session.delete_json("auth/sessions", {"sessions": [ended]})

    assert response.status_code == 200
    sql = [query["sql"] for query in queries.captured_queries]
    locks = [
        index
        for index, text in enumerate(sql)
        if f"FROM {ACCOUNT_TABLE}" in text and "FOR UPDATE" in text
    ]
    deletes = [
        index
        for index, text in enumerate(sql)
        if text.startswith("DELETE") and SESSION_TABLE in text
    ]
    assert locks
    assert deletes
    assert locks[0] < deletes[0]


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("_audit_rows_removed", "fake_google")
def test_ending_a_session_during_its_connect_deadlocks_with_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    account = _account()
    connecting = _signed_in()
    other_device = _signed_in()
    ending = _other_session_id(other_device)
    state = start(connecting, process="connect")["state"]
    deleted = threading.Event()
    answered = threading.Event()
    ended: list[object] = []
    connected: list[object] = []
    ends: list[threading.Thread] = []
    database_errors: list[str] = []

    def end_session() -> int:
        sent = {"sessions": [ending]}
        return int(other_device.delete_json("auth/sessions", sent).status_code)

    def lock_then_let_the_other_start(pk: int) -> None:
        """The callback holds the Account. Go on to its session row once the
        other request deleted that row, or waits for the Account."""
        lock_account(pk)
        ends.append(in_thread(end_session, ended))
        for _ in range(50):
            if deleted.wait(timeout=0.1) or _a_request_waits():
                return
        pytest.fail("The other request neither deleted the row nor waited.")

    def end_then_let_the_callback_wait(*args: Any) -> None:
        """The other request deleted the row. Commit once the callback waits
        for that row, or has answered."""
        end_sessions_by_player(*args)
        deleted.set()
        for _ in range(50):
            if answered.is_set() or _a_request_waits():
                return
        pytest.fail("The callback neither waited nor answered.")

    def note_error(execute: Any, *args: Any) -> Any:
        """A deadlock on the session's save would show only as the
        callback's ``error=unknown``."""
        try:
            return execute(*args)
        except OperationalError as error:
            database_errors.append(str(error))
            raise

    def connect() -> int:
        try:
            with connection.execute_wrapper(note_error):
                return int(come_back(connecting, state).status_code)
        finally:
            answered.set()

    monkeypatch.setattr(social_urls, "lock_account", lock_then_let_the_other_start)
    monkeypatch.setattr(
        session_views, "end_sessions_by_player", end_then_let_the_callback_wait
    )

    in_thread(connect, connected).join(60)
    ends[0].join(60)

    assert database_errors == []
    assert ended == [200]
    # The session ends once the callback commits: Django answers 400 when
    # that comes before the connecting session's last save.
    assert connected in ([302], [400])
    assert SocialAccount.objects.filter(user=account).exists()
    assert AuditEvent.objects.filter(action=AuditAction.SESSION_END).count() == 1
    assert connecting.get("auth/session").status_code == 401
