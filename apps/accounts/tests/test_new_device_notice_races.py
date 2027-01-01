"""Two first sign-ins from new devices at the same moment make one email,
and the other waits (ADR 0047).

Real transactions on two connections. Made-up data only.
"""

import threading

import pytest
from django.db import connection, transaction
from django.utils import timezone

from apps.accounts.devices import NEW_SIGN_IN, send_sign_in_alert
from apps.accounts.models import NewDeviceNotice
from apps.accounts.tests.factories import UserFactory
from apps.clubs.tests.locks import WAIT_SECONDS, wait_until_blocked_by_this_connection
from apps.emails.models import QueuedEmail

pytestmark = pytest.mark.django_db(transaction=True)


def test_two_sign_ins_at_once_queue_one_email(monkeypatch: pytest.MonkeyPatch) -> None:
    # A sent email's row goes: keep it to count it.
    monkeypatch.setattr(
        "apps.emails.tasks.send_queued_email.delay", lambda *args, **kwargs: None
    )
    account = UserFactory.create()
    at = timezone.now().isoformat()

    def second() -> None:
        try:
            send_sign_in_alert(account.pk, "app", at)
        finally:
            connection.close()

    thread = threading.Thread(target=second)
    try:
        with transaction.atomic():
            send_sign_in_alert(account.pk, "browser", at)
            thread.start()
            wait_until_blocked_by_this_connection()
    finally:
        thread.join(WAIT_SECONDS)

    assert QueuedEmail.objects.filter(template=NEW_SIGN_IN).count() == 1
    notice = NewDeviceNotice.objects.get()
    assert (notice.waiting, notice.first_waiting_client) == (1, "app")
