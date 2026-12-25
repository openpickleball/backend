"""A sign-out and the session sweep never deadlock (#369, ADR 0075).

Every ORM delete of a ``UserSession`` first sets its subscriptions'
link to null, then deletes the session: subscription row, then session
row. A sign-out must take them in the same order, or a sign-out and the
session sweep (or Account deletion, or allauth's purge) racing on one
session deadlock, and Postgres aborts one with an error. Runs in real
transactions on two connections: the sign-out pauses where it is about
to delete the subscriptions, the sweep then runs, and the sign-out goes
on. Made-up data and endpoints only.
"""

import threading
import time
from importlib import import_module
from types import SimpleNamespace
from typing import Any

import pytest
from allauth.usersessions.models import UserSession
from django.conf import settings
from django.contrib.sessions.models import Session
from django.db import connection

from apps.accounts.models import User
from apps.accounts.receivers import forget_session_on_logout
from apps.accounts.sessions import sweep_user_sessions
from apps.accounts.tests.factories import UserFactory
from apps.notifications import subscriptions
from apps.notifications.models import PushSubscription, endpoint_hash

pytestmark = pytest.mark.django_db(transaction=True)

ENDPOINT = "https://fcm.googleapis.com/fcm/send/made-up-sweep-race"
SWEEP_HEAD_START_SECONDS = 1.0


class _PausedModel:
    """Stands in for the subscription model in the sign-out's module: the
    first manager access waits until the test lets it go on."""

    def __init__(self, reached: threading.Event, go: threading.Event) -> None:
        self._reached, self._go = reached, go

    @property
    def objects(self) -> Any:
        self._reached.set()
        assert self._go.wait(timeout=30)
        return PushSubscription.objects


def test_a_sign_out_racing_the_session_sweep_does_not_deadlock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    account: User = UserFactory.create()
    store = import_module(settings.SESSION_ENGINE).SessionStore()
    store["made_up"] = 1
    store.create()
    key = store.session_key
    session = UserSession.objects.create(
        user=account, session_key=key, ip="192.0.2.1", user_agent="x"
    )
    PushSubscription.objects.create(
        account=account,
        session=session,
        endpoint=ENDPOINT,
        endpoint_hash=endpoint_hash(ENDPOINT),
        p256dh="made-up",
        auth="made-up",
    )
    # The Django session is gone, so the sweep deletes its row.
    Session.objects.filter(session_key=key).delete()
    reached, go = threading.Event(), threading.Event()
    monkeypatch.setattr(subscriptions, "PushSubscription", _PausedModel(reached, go))
    errors: list[BaseException] = []

    def run(work: Any) -> None:
        try:
            work()
        except BaseException as error:
            errors.append(error)
        finally:
            connection.close()

    request: Any = SimpleNamespace(session=SimpleNamespace(session_key=key))
    sign_out = threading.Thread(
        target=run, args=(lambda: forget_session_on_logout(None, request=request),)
    )
    sweep = threading.Thread(target=run, args=(sweep_user_sessions,))
    sign_out.start()
    try:
        assert reached.wait(timeout=10)
        sweep.start()
        time.sleep(SWEEP_HEAD_START_SECONDS)
    finally:
        go.set()
        sign_out.join(timeout=30)
        if sweep.is_alive() or sweep.ident is not None:
            sweep.join(timeout=30)

    assert errors == []
    assert not UserSession.objects.filter(session_key=key).exists()
