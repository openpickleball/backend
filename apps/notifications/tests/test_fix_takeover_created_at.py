"""A taken-over subscription starts afresh (#369, ADR 0075).

When another Account's browser registration takes a row over, its
``created_at`` is the takeover's time, so the first Account's time never
shows in the second Account's data export. The same Account registering
again keeps it. Made-up endpoints only.
"""

from datetime import timedelta

import pytest
from django.utils import timezone

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.notifications.models import PushSubscription
from apps.notifications.subscriptions import register
from apps.notifications.tests.test_api import _receiver_keys

pytestmark = pytest.mark.django_db

ENDPOINT = "https://fcm.googleapis.com/fcm/send/made-up-shared-browser"
LONG_AGO = timedelta(days=30)


def _register(account: User) -> PushSubscription:
    keys = _receiver_keys()
    return register(
        account,
        endpoint=ENDPOINT,
        p256dh=keys["p256dh"],
        auth=keys["auth"],
        session_key=None,
    )


def test_a_takeover_resets_created_at() -> None:
    first, second = UserFactory.create(), UserFactory.create()
    row = _register(first)
    PushSubscription.objects.filter(pk=row.pk).update(
        created_at=timezone.now() - LONG_AGO
    )

    _register(second)

    taken = PushSubscription.objects.get()
    assert taken.account_id == second.pk
    assert taken.created_at > timezone.now() - timedelta(minutes=1)


def test_the_same_account_keeps_created_at() -> None:
    account = UserFactory.create()
    row = _register(account)
    old = timezone.now() - LONG_AGO
    PushSubscription.objects.filter(pk=row.pk).update(created_at=old)

    _register(account)

    assert PushSubscription.objects.get().created_at == old
