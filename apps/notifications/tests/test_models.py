"""The stored notifications and push subscriptions (issue #369, ADR 0075).

Made-up data only. Push endpoints are made-up URLs on allowlisted hosts;
nothing is sent.
"""

import pytest
from django.db import IntegrityError, connection, transaction

from apps.accounts.tests.factories import UserFactory
from apps.encryption.keys import decrypt_text, is_token
from apps.exports.models import DataExport
from apps.matches.tests.factories import MatchFactory
from apps.notifications.models import (
    MATCH_KINDS,
    Notification,
    NotificationKind,
    PushSubscription,
    endpoint_hash,
)

pytestmark = pytest.mark.django_db

ENDPOINT = "https://fcm.googleapis.com/fcm/send/made-up-vexmoor-device"
P256DH = "BMadeUpReceiverKeyVexmoor"
AUTH = "MadeUpAuthVexmoor"


def test_the_seven_kinds() -> None:
    assert set(NotificationKind.values) == {
        "match_confirmation_requested",
        "match_disputed",
        "match_held",
        "match_recorded",
        "match_voided",
        "match_void_disputed",
        "data_export_ready",
    }
    assert NotificationKind.DATA_EXPORT_READY not in MATCH_KINDS
    assert set(MATCH_KINDS) == set(NotificationKind) - {
        NotificationKind.DATA_EXPORT_READY
    }


def test_a_match_notification_is_unread_when_made() -> None:
    match = MatchFactory.create()
    notification = Notification.objects.create(
        account=UserFactory.create(),
        kind=NotificationKind.MATCH_DISPUTED,
        match=match,
    )

    notification.refresh_from_db()
    assert notification.read_at is None
    assert notification.created_at is not None
    assert notification.match == match


@pytest.mark.parametrize("kind", sorted(MATCH_KINDS))
def test_a_match_kind_needs_a_match_and_no_export(kind: str) -> None:
    account = UserFactory.create()
    with pytest.raises(IntegrityError), transaction.atomic():
        Notification.objects.create(account=account, kind=kind)
    export = DataExport.objects.create(account=account)
    with pytest.raises(IntegrityError), transaction.atomic():
        Notification.objects.create(
            account=account, kind=kind, match=MatchFactory.create(), data_export=export
        )


def test_the_export_kind_needs_an_export_and_no_match() -> None:
    account = UserFactory.create()
    with pytest.raises(IntegrityError), transaction.atomic():
        Notification.objects.create(
            account=account, kind=NotificationKind.DATA_EXPORT_READY
        )
    export = DataExport.objects.create(account=account)
    with pytest.raises(IntegrityError), transaction.atomic():
        Notification.objects.create(
            account=account,
            kind=NotificationKind.DATA_EXPORT_READY,
            data_export=export,
            match=MatchFactory.create(),
        )


def test_an_unknown_kind_is_refused() -> None:
    with pytest.raises(IntegrityError), transaction.atomic():
        Notification.objects.create(
            account=UserFactory.create(), kind="made_up", match=MatchFactory.create()
        )


def test_the_export_notification_goes_with_its_export() -> None:
    account = UserFactory.create()
    export = DataExport.objects.create(account=account)
    Notification.objects.create(
        account=account, kind=NotificationKind.DATA_EXPORT_READY, data_export=export
    )

    export.delete()

    assert not Notification.objects.exists()


def test_str_shows_only_the_row_id_and_kind() -> None:
    account = UserFactory.create()
    notification = Notification.objects.create(
        account=account,
        kind=NotificationKind.MATCH_HELD,
        match=MatchFactory.create(),
    )
    text = str(notification)
    assert str(notification.pk) in text
    assert account.email not in text


def _raw(column: str, row: PushSubscription) -> str:
    with connection.cursor() as cursor:
        cursor.execute(
            f"SELECT {column} FROM notifications_pushsubscription WHERE id = %s",  # noqa: S608 - callers pass fixed column names
            [row.pk],
        )
        value: str = cursor.fetchone()[0]
    return value


def test_a_subscription_stores_its_endpoint_and_keys_encrypted() -> None:
    row = PushSubscription.objects.create(
        account=UserFactory.create(),
        endpoint=ENDPOINT,
        endpoint_hash=endpoint_hash(ENDPOINT),
        p256dh=P256DH,
        auth=AUTH,
    )

    for column, plain in (("endpoint", ENDPOINT), ("p256dh", P256DH), ("auth", AUTH)):
        raw = _raw(column, row)
        assert is_token(raw)
        assert "vexmoor" not in raw.lower()
        assert decrypt_text(raw) == plain
    row.refresh_from_db()
    assert row.endpoint == ENDPOINT
    assert row.last_used_at is not None
    assert row.created_at is not None
    assert row.session is None


def test_the_endpoint_hash_is_keyed_and_unique() -> None:
    digest = endpoint_hash(ENDPOINT)
    assert digest == endpoint_hash(ENDPOINT)
    assert digest != endpoint_hash(ENDPOINT + "x")
    assert "vexmoor" not in digest
    PushSubscription.objects.create(
        account=UserFactory.create(),
        endpoint=ENDPOINT,
        endpoint_hash=digest,
        p256dh=P256DH,
        auth=AUTH,
    )
    with pytest.raises(IntegrityError), transaction.atomic():
        PushSubscription.objects.create(
            account=UserFactory.create(),
            endpoint=ENDPOINT,
            endpoint_hash=digest,
            p256dh=P256DH,
            auth=AUTH,
        )


def test_a_subscriptions_str_shows_only_its_row_id() -> None:
    row = PushSubscription.objects.create(
        account=UserFactory.create(),
        endpoint=ENDPOINT,
        endpoint_hash=endpoint_hash(ENDPOINT),
        p256dh=P256DH,
        auth=AUTH,
    )
    assert str(row) == f"PushSubscription {row.pk}"
