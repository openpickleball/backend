"""A failed export notification never fails the build (#369, ADR 0075).

The build makes the in-app notification in its own transaction. When
that fails, the export is still built and its email still goes, as a
failed match notification never stops a notice email; only the error's
class is logged. Made-up data only.
"""

import logging
from collections.abc import Iterator
from typing import Any
from unittest import mock

import pytest
from django.core import mail
from django.db import connection

from apps.accounts.tests.factories import UserFactory
from apps.exports.models import DataExport, ExportStatus
from apps.exports.services import request_export
from apps.notifications import services as notification_services
from apps.notifications import tasks as notification_tasks
from apps.notifications.models import Notification

pytestmark = pytest.mark.django_db


@pytest.fixture
def pushes() -> Iterator[mock.MagicMock]:
    with mock.patch.object(notification_tasks.send_push, "delay") as patched:
        yield patched


def _failing_notify(*args: Any, **kwargs: Any) -> list[int]:
    # A real database error, which aborts the transaction it runs in.
    with connection.cursor() as cursor:
        cursor.execute("SELECT * FROM made_up_missing_table_vexmoor")
    raise AssertionError("unreachable")


def test_the_build_goes_on_without_its_notification(
    pushes: mock.MagicMock,
    django_capture_on_commit_callbacks: Any,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.WARNING, logger="apps")
    account = UserFactory.create()

    with (
        mock.patch.object(notification_services, "notify", _failing_notify),
        django_capture_on_commit_callbacks(execute=True),
    ):
        request_export(account)

    export = DataExport.objects.get(account=account)
    assert export.status == ExportStatus.READY
    [message] = mail.outbox
    assert message.to == [account.email]
    assert not Notification.objects.exists()
    pushes.assert_not_called()
    assert "ProgrammingError" in caplog.text
    assert "vexmoor" not in caplog.text
