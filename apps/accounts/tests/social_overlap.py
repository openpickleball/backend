"""Helpers for tests of a provider callback that overlaps another request
(#177, ADR 0151).

Google's stand-in is the meeting point: ``while_google_answers`` runs the
other request inside the token request, so nothing depends on timing.
Every wait is bounded, so code that blocks fails the test and never hangs
it. Made-up data only.
"""

import threading
from collections.abc import Callable
from typing import Any

import pytest
import requests
from allauth.account.models import EmailAddress
from django.conf import settings as django_settings
from django.contrib.sessions.middleware import SessionMiddleware
from django.db import connection, transaction

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.accounts.tests.google import FakeGoogle
from apps.accounts.tests.headless import BROWSER, PASSWORD, HeadlessSession
from apps.accounts.tests.social import error_of
from apps.audit.models import AuditAction, AuditEvent
from apps.partners.tests.admin_overlap import in_thread, waits_on_a_lock

EMAIL = "overlapping.player@example.org"
AUDIT_TABLE = f'"{AuditEvent._meta.db_table}"'


def remove_audit_rows() -> None:
    """Empty the audit table, which refuses the truncate that ends a
    transactional test once it has a row. The events must be real in these
    tests: their foreign key is one of the locks."""
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(f"ALTER TABLE {AUDIT_TABLE} DISABLE TRIGGER USER")
        cursor.execute(f"DELETE FROM {AUDIT_TABLE}")  # noqa: S608 - a fixed name
        cursor.execute(f"ALTER TABLE {AUDIT_TABLE} ENABLE TRIGGER USER")


def verified_player(email: str = EMAIL, **fields: Any) -> User:
    account: User = UserFactory.create(email=email, password=PASSWORD, **fields)
    EmailAddress.objects.create(user=account, email=email, primary=True, verified=True)
    return account


def signed_in(email: str = EMAIL) -> HeadlessSession:
    """A browser signed in by password, and just reauthenticated."""
    session = HeadlessSession(BROWSER)
    assert session.login(email).status_code == 200
    assert session.reauthenticate().status_code == 200
    return session


def same_browser(session: HeadlessSession) -> HeadlessSession:
    """Another request of the same browser: its cookies as they are now."""
    other = HeadlessSession(BROWSER)
    for name, morsel in session.client.cookies.items():
        other.client.cookies[name] = morsel.value
    return other


def is_signed_in(session: HeadlessSession) -> bool:
    return bool(session.get("auth/session").status_code == 200)


def other_session_id(session: HeadlessSession) -> str:
    """The public id of the Account's one other session."""
    listed = session.get("auth/sessions").json()["data"]
    (other,) = [str(item["id"]) for item in listed if not item["is_current"]]
    return other


def assert_admin_set_password_recorded(target: User) -> None:
    """One Audit Event says that staff changed ``target``'s password, and
    nothing else, in the admin."""
    (event,) = AuditEvent.objects.filter(action=AuditAction.ADMIN_CHANGE)
    assert event.target == target
    assert event.after is not None
    assert event.after["fields"] == ["password"]


def a_request_waits() -> bool:
    """Whether a request waits on a lock now, asked on another connection:
    inside a transaction the answer would not change."""
    answer: list[object] = []
    in_thread(lambda: waits_on_a_lock(timeout=0.2), answer).join(10)
    return answer == [True]


class OtherRequest:
    """A request on its own thread and connection.

    ``waited`` says whether it had to wait for a lock before it ended.
    """

    def __init__(self, act: Callable[[], object]) -> None:
        self.act = act
        self.outcome: list[object] = []
        self.waited = False
        self.thread: threading.Thread | None = None

    def run(self) -> None:
        """Start it, and return once it ended or waits on a lock."""
        self.thread = thread = in_thread(self.act, self.outcome)
        for _ in range(100):
            thread.join(0.1)
            if not thread.is_alive():
                return
            if a_request_waits():
                self.waited = True
                return
        pytest.fail("The other request neither ended nor waited on a lock.")

    def result(self) -> object:
        """What it returned, or the exception it raised."""
        assert self.thread is not None, "The other request never started."
        self.thread.join(30)
        assert not self.thread.is_alive()
        (outcome,) = self.outcome
        return outcome


# A request whose own session is ended by another one while it commits. Django
# saves the session after the commit, and answers 400 instead of 302 when the
# other request has deleted it by then. The change is committed either way, so
# both answers are right.
either_session_order = pytest.mark.parametrize(
    ("ended_first", "answers"),
    [(False, (302, 400)), (True, (400,))],
    ids=["as_it_comes", "session_ended_first"],
)


def save_session_after(monkeypatch: pytest.MonkeyPatch, other: OtherRequest) -> None:
    """Once ``other`` has started, let every other request save its session
    only after ``other`` ended.

    When ``other`` ends the session of the request that overlaps it, that
    request then finds its session gone, and Django answers 400. Left to chance, that order
    made tests fail at random (#953).
    """
    process_response = SessionMiddleware.process_response

    def wait_then_process(
        middleware: SessionMiddleware, request: Any, response: Any
    ) -> Any:
        if other.thread not in (None, threading.current_thread()):
            other.result()
        return process_response(middleware, request, response)

    monkeypatch.setattr(SessionMiddleware, "process_response", wait_then_process)


def answer_after(act: Callable[[], object], change: Callable[[], object]) -> Any:
    """What the request ``act`` answers when ``change`` commits while it
    waits for the overlapping player's Account."""
    other = OtherRequest(act)
    with transaction.atomic():
        User.objects.select_for_update(no_key=True).get(email=EMAIL)
        change()
        other.run()
    answer = other.result()
    assert other.waited
    return answer


def while_google_answers(
    monkeypatch: pytest.MonkeyPatch, google: FakeGoogle, act: Callable[[], object]
) -> None:
    """Run ``act`` inside every token request, before Google answers."""
    answer = google.request

    def request(
        session: requests.Session, method: str, url: str, **kwargs: Any
    ) -> requests.Response:
        act()
        return answer(session, method, url, **kwargs)

    monkeypatch.setattr(google, "request", request)


def assert_overtaken(response: Any) -> None:
    """``error=unknown``, with the session cookie neither set nor deleted."""
    assert error_of(response) == "unknown"
    assert django_settings.SESSION_COOKIE_NAME not in response.cookies
