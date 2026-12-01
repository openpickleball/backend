"""Registering from a session that is already gone keeps nothing (#369,
ADR 0075 item 7): a sign-out deletes the subscription, so one made by
a signed-out session must not stay. A session that simply has no
``UserSession`` row (from before user sessions, a test login) still
registers, unlinked. Made-up data and endpoints only.
"""

from importlib import import_module
from typing import Any

import pytest
from django.conf import settings

from apps.accounts.tests.factories import UserFactory
from apps.notifications.models import PushSubscription
from apps.notifications.subscriptions import register
from apps.notifications.tests.test_api import _receiver_keys

pytestmark = pytest.mark.django_db

ENDPOINT = "https://fcm.googleapis.com/fcm/send/made-up-ended"


def test_a_signed_out_session_keeps_nothing(
    django_capture_on_commit_callbacks: Any,
) -> None:
    keys = _receiver_keys()

    with django_capture_on_commit_callbacks(execute=True):
        register(
            UserFactory.create(),
            endpoint=ENDPOINT,
            p256dh=keys["p256dh"],
            auth=keys["auth"],
            session_key="made-up-key-of-a-signed-out-session",
        )

    # The re-check after commit finds the session gone.
    assert not PushSubscription.objects.exists()


def test_a_live_session_with_no_row_registers_unlinked(
    django_capture_on_commit_callbacks: Any,
) -> None:
    store = import_module(settings.SESSION_ENGINE).SessionStore()
    store["made_up"] = 1
    store.create()
    keys = _receiver_keys()

    with django_capture_on_commit_callbacks(execute=True):
        register(
            UserFactory.create(),
            endpoint=ENDPOINT,
            p256dh=keys["p256dh"],
            auth=keys["auth"],
            session_key=store.session_key,
        )

    assert PushSubscription.objects.get().session_id is None
