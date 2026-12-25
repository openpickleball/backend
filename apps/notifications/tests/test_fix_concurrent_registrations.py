"""Two registrations of one Account never pass the limit (#369, ADR 0075).

Registration locks the Account row ``FOR NO KEY UPDATE``, so a second
registration waits for the first to commit, then sees its row and keeps
only the newest ``PUSH_SUBSCRIPTIONS_PER_ACCOUNT``. Runs in real
transactions: another connection holds the Account the same way and
adds a subscription while this registration runs. Made-up endpoints
only.
"""

import threading
import time

import pytest
from django.db import connection, transaction
from django.test import override_settings
from django.utils import timezone

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.notifications.models import PushSubscription, endpoint_hash
from apps.notifications.subscriptions import register
from apps.notifications.tests.test_api import _receiver_keys

pytestmark = pytest.mark.django_db(transaction=True)

ENDPOINT = "https://fcm.googleapis.com/fcm/send/made-up-concurrent"
HOLD_SECONDS = 1.5


@override_settings(PUSH_SUBSCRIPTIONS_PER_ACCOUNT=1)
def test_a_second_registration_waits_and_keeps_the_limit() -> None:
    account: User = UserFactory.create()
    locked = threading.Event()

    def other_registration() -> None:
        try:
            with transaction.atomic():
                list(User.objects.select_for_update(no_key=True).filter(pk=account.pk))
                locked.set()
                time.sleep(HOLD_SECONDS)
                PushSubscription.objects.create(
                    account=account,
                    endpoint=f"{ENDPOINT}-other",
                    endpoint_hash=endpoint_hash(f"{ENDPOINT}-other"),
                    p256dh="made-up",
                    auth="made-up",
                    last_used_at=timezone.now(),
                )
        finally:
            connection.close()

    other = threading.Thread(target=other_registration)
    other.start()
    assert locked.wait(timeout=10)
    keys = _receiver_keys()
    try:
        register(
            account,
            endpoint=f"{ENDPOINT}-mine",
            p256dh=keys["p256dh"],
            auth=keys["auth"],
            session_key=None,
        )
    finally:
        other.join(timeout=30)

    assert PushSubscription.objects.filter(account=account).count() == 1
