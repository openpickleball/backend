"""Making in-app notifications (issue #369, ADR 0075). Made-up data only."""

import logging
from collections.abc import Callable
from typing import Any
from unittest import mock

import pytest
from django.test import override_settings
from kombu.exceptions import OperationalError

from apps.accounts.tests.factories import UserFactory
from apps.exports.models import DataExport
from apps.matches.tests.factories import MatchFactory
from apps.notifications import services, tasks
from apps.notifications.models import Notification, NotificationKind

pytestmark = pytest.mark.django_db

Capture = Callable[..., Any]


def test_notify_makes_one_notification_per_match() -> None:
    account = UserFactory.create()
    matches = [MatchFactory.create() for _ in range(3)]

    ids = services.notify(account, NotificationKind.MATCH_RECORDED, matches=matches)

    rows = list(Notification.objects.filter(pk__in=ids).order_by("pk"))
    assert len(rows) == 3
    assert [row.match_id for row in rows] == [match.pk for match in matches]
    assert {row.account_id for row in rows} == {account.pk}
    assert {row.kind for row in rows} == {NotificationKind.MATCH_RECORDED}
    assert all(row.read_at is None for row in rows)


def test_notify_for_an_export_makes_one() -> None:
    account = UserFactory.create()
    export = DataExport.objects.create(account=account)

    [notification_id] = services.notify(
        account, NotificationKind.DATA_EXPORT_READY, data_export=export
    )

    row = Notification.objects.get(pk=notification_id)
    assert row.data_export_id == export.pk
    assert row.match_id is None


def test_notify_skips_an_inactive_account() -> None:
    account = UserFactory.create(is_active=False)

    ids = services.notify(
        account, NotificationKind.MATCH_DISPUTED, matches=[MatchFactory.create()]
    )

    assert ids == []
    assert not Notification.objects.exists()


def test_notify_reads_is_active_from_the_database() -> None:
    account = UserFactory.create()
    stale = type(account).objects.get(pk=account.pk)
    account.is_active = False
    account.save(update_fields=["is_active"])

    assert (
        services.notify(
            stale, NotificationKind.MATCH_HELD, matches=[MatchFactory.create()]
        )
        == []
    )


@override_settings(NOTIFICATIONS_PER_ACCOUNT=3)
def test_notify_keeps_only_the_newest_per_account() -> None:
    account = UserFactory.create()
    other = UserFactory.create()
    services.notify(other, NotificationKind.MATCH_HELD, matches=[MatchFactory.create()])
    first = services.notify(
        account,
        NotificationKind.MATCH_HELD,
        matches=[MatchFactory.create() for _ in range(2)],
    )
    second = services.notify(
        account,
        NotificationKind.MATCH_RECORDED,
        matches=[MatchFactory.create() for _ in range(2)],
    )

    kept = set(
        Notification.objects.filter(account=account).values_list("pk", flat=True)
    )
    assert kept == {first[1], *second}
    assert Notification.objects.filter(account=other).count() == 1


def test_queue_push_queues_the_task_with_row_ids_after_commit(
    django_capture_on_commit_callbacks: Capture,
) -> None:
    with (
        mock.patch.object(tasks.send_push, "delay") as delay,
        django_capture_on_commit_callbacks(execute=True) as callbacks,
    ):
        services.queue_push([3, 1, 2])
        assert delay.call_count == 0

    assert len(callbacks) == 1
    delay.assert_called_once_with([3, 1, 2])


def test_queue_push_with_nothing_queues_nothing(
    django_capture_on_commit_callbacks: Capture,
) -> None:
    with (
        mock.patch.object(tasks.send_push, "delay") as delay,
        django_capture_on_commit_callbacks(execute=True) as callbacks,
    ):
        services.queue_push([])

    assert callbacks == []
    delay.assert_not_called()


def test_a_broker_error_is_logged_by_class_only(
    django_capture_on_commit_callbacks: Capture, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.ERROR, logger="apps.notifications")
    with (
        mock.patch.object(
            tasks.send_push, "delay", side_effect=OperationalError("vexmoor detail")
        ),
        django_capture_on_commit_callbacks(execute=True),
    ):
        services.queue_push([7])

    assert "OperationalError" in caplog.text
    assert "vexmoor" not in caplog.text
