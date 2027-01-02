"""A new sign-in that completes while the login address changes is told to
the address it was made with (ADR 0047). Made-up data only.
"""

from typing import Any

import pytest
from django.test import RequestFactory
from django.utils import timezone

from apps.accounts.devices import NEW_SIGN_IN, note_sign_in, send_sign_in_alert
from apps.accounts.models import NewDeviceNotice, User
from apps.accounts.tests.factories import UserFactory
from apps.clubs.tests.factories import verify_login_address
from apps.emails.models import QueuedEmail

OLD = "changing.old@example.org"
NEW = "changing.new@example.org"


@pytest.fixture(autouse=True)
def _keep_queued_emails(monkeypatch: pytest.MonkeyPatch) -> None:
    """A sent email's row goes: keep it to read it."""
    monkeypatch.setattr(
        "apps.emails.tasks.send_queued_email.delay", lambda *args, **kwargs: None
    )


def _account() -> User:
    account: User = verify_login_address(UserFactory.create(email=OLD))
    return account


def _change_address(account: User) -> None:
    changed = User.objects.get(pk=account.pk)
    changed.email = NEW
    changed.save()


def _told() -> list[str]:
    emails = QueuedEmail.objects.filter(template=NEW_SIGN_IN).order_by("pk")
    return [email.to for email in emails]


@pytest.mark.django_db
def test_a_sign_in_is_told_to_the_address_it_was_made_with(
    django_capture_on_commit_callbacks: Any,
) -> None:
    account = _account()
    with django_capture_on_commit_callbacks() as callbacks:
        note_sign_in(RequestFactory().post("/"), account, True)
    _change_address(account)
    # The new address has had its email, and another sign-in waits.
    for _ in range(2):
        send_sign_in_alert(account.pk, "app", timezone.now().isoformat())
    assert _told() == [NEW]
    row = NewDeviceNotice.objects.values().get()

    for callback in callbacks:
        callback()

    assert _told() == [NEW, OLD]
    assert "times" not in QueuedEmail.objects.get(to=OLD, template=NEW_SIGN_IN).body
    assert NewDeviceNotice.objects.values().get() == row
