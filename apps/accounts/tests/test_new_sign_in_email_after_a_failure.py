"""A new sign-in email that cannot be queued is sent later (ADR 0047).

The sign-in is counted whatever becomes of its email, and the next run of
the task tells it, with any that waited before it. Made-up data only.
"""

from datetime import timedelta
from typing import Any

import pytest
from django.utils import timezone

from apps.accounts import devices
from apps.accounts.devices import NEW_SIGN_IN, send_sign_in_alert
from apps.accounts.models import NewDeviceNotice, User
from apps.accounts.tasks import send_waiting_device_notices
from apps.accounts.tests.factories import UserFactory
from apps.clubs.tests.factories import verify_login_address
from apps.emails.models import QueuedEmail

pytestmark = pytest.mark.django_db


def _sign_in(account: User) -> None:
    send_sign_in_alert(account.pk, "browser", timezone.now().isoformat())


def _bodies() -> list[str]:
    emails = QueuedEmail.objects.filter(template=NEW_SIGN_IN).order_by("pk")
    return [email.body for email in emails]


def _refuse(*args: Any, **kwargs: Any) -> Any:
    raise RuntimeError("made-up failure")


@pytest.mark.parametrize("step", ["render_sign_in_alert", "queue_email"])
def test_a_first_sign_in_is_told_by_the_next_run(
    step: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    account: User = verify_login_address(UserFactory.create())
    with monkeypatch.context() as patched:
        patched.setattr(devices, step, _refuse)
        _sign_in(account)
    assert _bodies() == []

    send_waiting_device_notices()

    assert len(_bodies()) == 1
    send_waiting_device_notices()
    assert len(_bodies()) == 1


@pytest.mark.parametrize("step", ["render_sign_in_alert", "queue_email"])
def test_a_sign_in_after_one_that_waits_is_told_with_it(
    step: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    account: User = verify_login_address(UserFactory.create())
    _sign_in(account)
    _sign_in(account)
    NewDeviceNotice.objects.update(last_sent_at=timezone.now() - timedelta(hours=1))
    with monkeypatch.context() as patched:
        patched.setattr(devices, step, _refuse)
        _sign_in(account)
    assert len(_bodies()) == 1

    send_waiting_device_notices()

    [_, later] = _bodies()
    assert "2 times" in later
