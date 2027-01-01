"""Two first sign-ins from new devices at the same moment make one email,
and the other waits. A change of the login address waits for a sign-in that
is being counted, and tells it to the old address (ADR 0047).

Real transactions on two connections. Made-up data only.
"""

import threading
from typing import Any

import pytest
from django.db import connection, transaction
from django.utils import timezone

from apps.accounts import devices
from apps.accounts.devices import NEW_SIGN_IN, send_sign_in_alert
from apps.accounts.models import NewDeviceNotice, User
from apps.accounts.tests.factories import UserFactory
from apps.clubs.tests.factories import verify_login_address
from apps.clubs.tests.locks import WAIT_SECONDS, wait_until_blocked_by_this_connection
from apps.emails.models import QueuedEmail
from apps.emails.services import queue_email

pytestmark = pytest.mark.django_db(transaction=True)

OLD = "changing.old@example.org"
NEW = "changing.new@example.org"


def _told() -> list[str]:
    emails = QueuedEmail.objects.filter(template=NEW_SIGN_IN).order_by("pk")
    return [email.to for email in emails]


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


@pytest.mark.parametrize("first", [False, True], ids=["told before", "first failed"])
def test_a_change_of_address_waits_for_a_sign_in_being_counted(
    first: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "apps.emails.tasks.send_queued_email.delay", lambda *args, **kwargs: None
    )
    account = verify_login_address(UserFactory.create(email=OLD))
    at = timezone.now().isoformat()
    before = [] if first else [OLD]
    if not first:
        send_sign_in_alert(account.pk, "browser", at)
    failures = ["made-up failure"] if first else []

    def queue(*args: Any, **kwargs: Any) -> Any:
        if failures:
            raise RuntimeError(failures.pop())
        return queue_email(*args, **kwargs)

    monkeypatch.setattr(devices, "queue_email", queue)

    def change() -> None:
        try:
            changed = User.objects.get(pk=account.pk)
            changed.email = NEW
            changed.save()
        finally:
            connection.close()

    thread = threading.Thread(target=change)
    try:
        with transaction.atomic():
            send_sign_in_alert(account.pk, "browser", at)
            assert _told() == before
            thread.start()
            wait_until_blocked_by_this_connection()
    finally:
        thread.join(WAIT_SECONDS)

    account.refresh_from_db()
    assert account.email == NEW
    assert _told() == [*before, OLD]
    assert NewDeviceNotice.objects.get().waiting == 0
