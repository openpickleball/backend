"""The export never reads a push subscription's keys (#369, ADR 0075).

The push_subscriptions section needs only the endpoint's host and the
two times, so the builder never loads or decrypts ``p256dh`` and
``auth``: with values there no key can decrypt, the export still
builds. Made-up data only.
"""

import pytest
from django.db import connection

from apps.accounts.tests.factories import UserFactory
from apps.exports.builder import build_export
from apps.notifications.models import PushSubscription, endpoint_hash

pytestmark = pytest.mark.django_db

ENDPOINT = "https://web.push.apple.com/made-up-keys-unread"


def test_the_keys_are_never_decrypted() -> None:
    account = UserFactory.create()
    row = PushSubscription.objects.create(
        account=account,
        endpoint=ENDPOINT,
        endpoint_hash=endpoint_hash(ENDPOINT),
        p256dh="made-up",
        auth="made-up",
    )
    with connection.cursor() as cursor:
        cursor.execute(
            "UPDATE notifications_pushsubscription SET p256dh = %s, auth = %s "
            "WHERE id = %s",
            ["not-a-token", "not-a-token", row.pk],
        )

    [item] = build_export(account).push_subscriptions

    assert item.service_host == "web.push.apple.com"
