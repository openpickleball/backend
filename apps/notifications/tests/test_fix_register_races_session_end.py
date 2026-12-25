"""A registration racing the end of its session never leaks or fails
(#369, ADR 0075 item 7).

A sign-out, or the player ending the session from the session list,
deletes the subscriptions that session registered. A registration that
runs at the same time must not leave one behind, whether it read its
session before or after the ending path deleted it, and nothing may
fail: not the registration (inside an outer transaction too), and not
the session delete. Runs in real transactions on two connections; the
ending path runs while the registration is paused at a fixed point.
Made-up data and endpoints only.
"""

import threading
from collections.abc import Callable
from importlib import import_module
from types import SimpleNamespace
from typing import Any

import pytest
from allauth.core import context
from allauth.usersessions.models import UserSession
from django.conf import settings
from django.db import connection, transaction
from django.db.models.sql.subqueries import DeleteQuery
from django.test import RequestFactory

from apps.accounts import sessions as account_sessions
from apps.accounts.models import User
from apps.accounts.receivers import forget_session_on_logout
from apps.accounts.sessions import end_sessions_by_player, forget_session
from apps.accounts.social_adapter import lock_account
from apps.accounts.tests.factories import UserFactory
from apps.notifications import subscriptions
from apps.notifications.models import PushSubscription
from apps.notifications.tests.test_api import _receiver_keys

pytestmark = pytest.mark.django_db(transaction=True)

ENDPOINT = "https://fcm.googleapis.com/fcm/send/made-up-racing-end"
WAIT_SECONDS = 1.5


def _session(account: User) -> str:
    store = import_module(settings.SESSION_ENGINE).SessionStore()
    store["made_up"] = 1
    store.create()
    UserSession.objects.create(
        user=account, session_key=store.session_key, ip="192.0.2.1", user_agent="x"
    )
    key: str = store.session_key
    return key


def _sign_out(account: User, key: str) -> None:
    request: Any = SimpleNamespace(session=SimpleNamespace(session_key=key))
    forget_session_on_logout(sender=None, request=request)


def _end_from_list(account: User, key: str) -> None:
    other = import_module(settings.SESSION_ENGINE).SessionStore()
    other.create()
    request = RequestFactory().get("/")
    request.session = other
    request.user = account
    with context.request_context(request), transaction.atomic():
        # First, as the session list's view does (#833).
        lock_account(account.pk)
        end_sessions_by_player(
            request, account, list(UserSession.objects.filter(session_key=key))
        )


def _timeout(account: User, key: str) -> None:
    forget_session(key)


class _Race:
    """Runs an ending path on another connection, once, from a hook."""

    def __init__(self, end: Callable[[User, str], None], account: User, key: str):
        self.end, self.account, self.key = end, account, key
        self.errors: list[BaseException] = []
        self.thread: threading.Thread | None = None

    def _run(self) -> None:
        try:
            self.end(self.account, self.key)
        except BaseException as error:
            self.errors.append(error)
        finally:
            connection.close()

    def start(self) -> None:
        if self.thread is None:
            self.thread = threading.Thread(target=self._run)
            self.thread.start()
            # An ending path that must wait for this registration cannot
            # finish here; one that need not wait finishes first.
            self.thread.join(timeout=WAIT_SECONDS)

    def join(self) -> None:
        if self.thread is not None:
            self.thread.join(timeout=30)


class _BeforeSessionRead:
    """Stands in for the session model in ``subscriptions``: the first
    manager access runs the race, so the registration reads the session
    after the ending path deleted it."""

    def __init__(self, race: _Race) -> None:
        self._race = race

    @property
    def objects(self) -> Any:
        self._race.start()
        return UserSession.objects

    def __getattr__(self, name: str) -> Any:
        return getattr(UserSession, name)


def _after_write(race: _Race, monkeypatch: pytest.MonkeyPatch) -> None:
    original = subscriptions._upsert

    def write_then_race(*args: Any, **kwargs: Any) -> PushSubscription:
        row = original(*args, **kwargs)
        race.start()
        return row

    monkeypatch.setattr(subscriptions, "_upsert", write_then_race)


def _after_read(race: _Race, monkeypatch: pytest.MonkeyPatch) -> None:
    original = subscriptions._upsert

    def race_then_write(*args: Any, **kwargs: Any) -> PushSubscription:
        race.start()
        return original(*args, **kwargs)

    monkeypatch.setattr(subscriptions, "_upsert", race_then_write)


def _before_read(race: _Race, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(subscriptions, "UserSession", _BeforeSessionRead(race))


def _register(account: User, key: str) -> None:
    keys = _receiver_keys()
    subscriptions.register(
        account,
        endpoint=ENDPOINT,
        p256dh=keys["p256dh"],
        auth=keys["auth"],
        session_key=key,
    )


@pytest.fixture(autouse=True)
def _no_audit(monkeypatch: pytest.MonkeyPatch) -> None:
    # The audit table refuses the teardown's flush once it has a row.
    monkeypatch.setattr(account_sessions, "record_event", lambda **kwargs: None)


@pytest.mark.parametrize("end", [_sign_out, _end_from_list])
@pytest.mark.parametrize("hook", [_before_read, _after_read])
def test_no_subscription_survives_its_session_ending(
    monkeypatch: pytest.MonkeyPatch,
    end: Callable[[User, str], None],
    hook: Callable[[_Race, pytest.MonkeyPatch], None],
) -> None:
    account: User = UserFactory.create()
    key = _session(account)
    race = _Race(end, account, key)
    hook(race, monkeypatch)

    try:
        _register(account, key)
    finally:
        race.join()

    assert race.errors == []
    assert not UserSession.objects.filter(session_key=key).exists()
    assert not PushSubscription.objects.exists()


def test_inside_an_outer_transaction_nothing_escapes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    account: User = UserFactory.create()
    key = _session(account)
    race = _Race(_sign_out, account, key)
    _after_read(race, monkeypatch)

    try:
        with transaction.atomic():
            _register(account, key)
    finally:
        race.join()

    assert race.errors == []
    assert not PushSubscription.objects.exists()


def test_a_session_delete_never_fails_because_of_a_subscription(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The timeout path deletes the session row: it handles what links to
    # the row, then pauses right before its DELETE while the
    # registration's row commits, then deletes.
    account: User = UserFactory.create()
    key = _session(account)
    race = _Race(_timeout, account, key)
    reached, go = threading.Event(), threading.Event()
    original_delete = DeleteQuery.delete_batch

    def paused_delete(self: DeleteQuery, *args: Any, **kwargs: Any) -> Any:
        if threading.current_thread() is race.thread:
            reached.set()
            assert go.wait(timeout=30)
        return original_delete(self, *args, **kwargs)

    monkeypatch.setattr(DeleteQuery, "delete_batch", paused_delete)
    original_upsert = subscriptions._upsert

    def write_then_race(*args: Any, **kwargs: Any) -> PushSubscription:
        row = original_upsert(*args, **kwargs)
        race.thread = threading.Thread(target=race._run)
        race.thread.start()
        assert reached.wait(timeout=10)
        return row

    monkeypatch.setattr(subscriptions, "_upsert", write_then_race)

    try:
        _register(account, key)
    finally:
        go.set()
        race.join()

    assert race.errors == []
    assert not UserSession.objects.filter(session_key=key).exists()
