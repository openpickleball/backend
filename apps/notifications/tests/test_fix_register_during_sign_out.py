"""A registration racing a sign-out of its own session (#369, ADR 0075).

The device signs out while its registration runs. The registration must
answer normally, never a 500 or a misleading 400, and the sign-out must
succeed; no subscription may be left linked to the ended session, and
none registered by it may stay linked. Runs in real transactions: the
sign-out runs on another connection, started after the registration has
read its session. Made-up data and endpoints only.
"""

import threading
from importlib import import_module
from types import SimpleNamespace
from typing import Any

import pytest
from allauth.usersessions.models import UserSession
from django.conf import settings
from django.db import connection

from apps.accounts.models import User
from apps.accounts.receivers import forget_session_on_logout
from apps.accounts.tests.factories import UserFactory
from apps.notifications import subscriptions
from apps.notifications.models import PushSubscription
from apps.notifications.tests.test_api import _receiver_keys

pytestmark = pytest.mark.django_db(transaction=True)

ENDPOINT = "https://fcm.googleapis.com/fcm/send/made-up-signing-out"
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


@pytest.mark.parametrize("registered_before", [False, True])
def test_a_sign_out_during_registration_leaves_no_linked_row(
    monkeypatch: pytest.MonkeyPatch, registered_before: bool
) -> None:
    account: User = UserFactory.create()
    key = _session(account)
    keys = _receiver_keys()
    if registered_before:
        subscriptions.register(
            account,
            endpoint=ENDPOINT,
            p256dh=keys["p256dh"],
            auth=keys["auth"],
            session_key=None,
        )
    errors: list[BaseException] = []

    def sign_out() -> None:
        try:
            request: Any = SimpleNamespace(session=SimpleNamespace(session_key=key))
            forget_session_on_logout(sender=None, request=request)
        except BaseException as error:
            errors.append(error)
        finally:
            connection.close()

    original = subscriptions._upsert

    def sign_out_meanwhile(*args: Any, **kwargs: Any) -> PushSubscription:
        other = threading.Thread(target=sign_out)
        other.start()
        # A sign-out that must wait for this registration cannot finish
        # here; one that need not wait finishes first.
        other.join(timeout=WAIT_SECONDS)
        threads.append(other)
        return original(*args, **kwargs)

    threads: list[threading.Thread] = []
    monkeypatch.setattr(subscriptions, "_upsert", sign_out_meanwhile)

    try:
        subscriptions.register(
            account,
            endpoint=ENDPOINT,
            p256dh=keys["p256dh"],
            auth=keys["auth"],
            session_key=key,
        )
    finally:
        for thread in threads:
            thread.join(timeout=30)

    assert errors == []
    assert not UserSession.objects.filter(session_key=key).exists()
    for row in PushSubscription.objects.all():
        assert row.session_id is None
