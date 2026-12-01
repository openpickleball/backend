"""The data export holds the Account's notifications and push
subscriptions (#369, ADR 0075 item 4).

A notification gives its kind, its Match's OPEN Code, and its created and
read times. A push subscription gives only its push service's host and
its created and last used times: never the endpoint or a key. Made-up
data only.
"""

import json

import pytest
from django.utils import timezone

from apps.accounts.tests.factories import UserFactory
from apps.exports.builder import build_export
from apps.exports.models import DataExport
from apps.matches.tests.factories import MatchFactory
from apps.notifications.models import (
    Notification,
    NotificationKind,
    PushSubscription,
    endpoint_hash,
)
from apps.notifications.services import notify

pytestmark = pytest.mark.django_db

ENDPOINT = "https://wns2-par02p.notify.windows.com/w/?token=made-up-quillmere"


def test_the_accounts_notifications_are_exported() -> None:
    account = UserFactory.create()
    match = MatchFactory.create()
    [read_id] = notify(account, NotificationKind.MATCH_DISPUTED, matches=[match])
    Notification.objects.filter(pk=read_id).update(read_at=timezone.now())
    export = DataExport.objects.create(account=account)
    notify(account, NotificationKind.DATA_EXPORT_READY, data_export=export)
    notify(
        UserFactory.create(),
        NotificationKind.MATCH_HELD,
        matches=[MatchFactory.create()],
    )

    exported = build_export(account).notifications

    assert [(item.kind, item.match) for item in exported] == [
        ("match_disputed", str(match.public_code)),
        ("data_export_ready", None),
    ]
    assert exported[0].read_at is not None
    assert exported[1].read_at is None
    assert all(item.created_at is not None for item in exported)


def test_only_the_push_service_host_and_times_are_exported() -> None:
    account = UserFactory.create()
    row = PushSubscription.objects.create(
        account=account,
        endpoint=ENDPOINT,
        endpoint_hash=endpoint_hash(ENDPOINT),
        p256dh="made-up-p256dh-quillmere",
        auth="made-up-auth-quillmere",
    )

    out = build_export(account)

    [item] = out.push_subscriptions
    assert item.model_dump() == {
        "service_host": "wns2-par02p.notify.windows.com",
        "created_at": row.created_at,
        "last_used_at": row.last_used_at,
    }
    text = json.dumps(json.loads(out.model_dump_json()))
    assert "quillmere" not in text
    assert endpoint_hash(ENDPOINT) not in text
