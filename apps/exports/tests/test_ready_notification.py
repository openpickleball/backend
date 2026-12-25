"""The data export ready notification (issue #369, ADR 0075).

The build that mails the link also makes one in-app notification for the
Account, in the same transaction, and queues one push for it after
commit. The notification goes with its export. Made-up data only.
"""

from collections.abc import Iterator
from typing import Any
from unittest import mock

import pytest
from django.core import mail

from apps.accounts.tests.factories import UserFactory
from apps.exports import tasks
from apps.exports.models import DataExport
from apps.exports.services import build_data_export, request_export
from apps.notifications import tasks as notification_tasks
from apps.notifications.models import Notification, NotificationKind

pytestmark = pytest.mark.django_db


@pytest.fixture
def pushes() -> Iterator[mock.MagicMock]:
    with mock.patch.object(notification_tasks.send_push, "delay") as patched:
        yield patched


def test_the_build_notifies_the_account_and_pushes_once(
    pushes: mock.MagicMock, django_capture_on_commit_callbacks: Any
) -> None:
    account = UserFactory.create()
    with django_capture_on_commit_callbacks(execute=True):
        request_export(account)

    [message] = mail.outbox
    assert message.to == [account.email]
    [notification] = Notification.objects.all()
    assert notification.account_id == account.pk
    assert notification.kind == NotificationKind.DATA_EXPORT_READY
    assert notification.data_export_id == DataExport.objects.get(account=account).pk
    assert notification.match_id is None
    pushes.assert_called_once_with([notification.pk])


def test_no_build_no_notification(pushes: mock.MagicMock) -> None:
    account = UserFactory.create()
    with mock.patch.object(tasks.build_data_export, "delay"):
        export = request_export(account)
    account.is_active = False
    account.save(update_fields=["is_active"])

    assert build_data_export(export.pk) is False

    assert not Notification.objects.exists()
    pushes.assert_not_called()


def test_a_new_request_deletes_the_earlier_exports_notification(
    pushes: mock.MagicMock, django_capture_on_commit_callbacks: Any
) -> None:
    account = UserFactory.create()
    with django_capture_on_commit_callbacks(execute=True):
        request_export(account)
    assert Notification.objects.count() == 1

    with mock.patch.object(tasks.build_data_export, "delay"):
        request_export(account)

    assert not Notification.objects.exists()
