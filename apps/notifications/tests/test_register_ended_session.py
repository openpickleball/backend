"""Registering from a session that is already gone stores nothing (#369,
ADR 0075 item 7): a sign-out deletes the subscription, so one made by
a signed-out session must not stay. A session that simply has no
``UserSession`` row (from before user sessions, a test login) still
registers, unlinked. Made-up data and endpoints only.
"""

from importlib import import_module

import pytest
from django.conf import settings

from apps.accounts.tests.factories import UserFactory
from apps.notifications.models import PushSubscription
from apps.notifications.subscriptions import register
from apps.notifications.tests.test_api import _receiver_keys

pytestmark = pytest.mark.django_db

ENDPOINT = "https://fcm.googleapis.com/fcm/send/made-up-ended"


def test_a_signed_out_session_stores_nothing() -> None:
    keys = _receiver_keys()

    row = register(
        UserFactory.create(),
        endpoint=ENDPOINT,
        p256dh=keys["p256dh"],
        auth=keys["auth"],
        session_key="made-up-key-of-a-signed-out-session",
    )

    assert row.pk is None
    assert not PushSubscription.objects.exists()


def test_a_live_session_with_no_row_registers_unlinked() -> None:
    store = import_module(settings.SESSION_ENGINE).SessionStore()
    store["made_up"] = 1
    store.create()
    keys = _receiver_keys()

    row = register(
        UserFactory.create(),
        endpoint=ENDPOINT,
        p256dh=keys["p256dh"],
        auth=keys["auth"],
        session_key=store.session_key,
    )

    assert row.pk is not None
    assert PushSubscription.objects.get().session_id is None
