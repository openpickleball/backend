"""Sign-ins from new devices that wait for the next email (ADR 0047).

At most one new sign-in email an hour goes to an Account, and each sign-in
is told in one: at once, by ``send_waiting_device_notices``, or with the
next sign-in. Made-up data only.
"""

from datetime import timedelta
from typing import Any

import pytest
from allauth.account.models import EmailAddress
from celery.schedules import crontab
from django.conf import settings
from django.utils import timezone

from apps.accounts import devices
from apps.accounts.deleted import DELETED_EMAIL_DOMAIN, DELETED_EMAIL_PREFIX
from apps.accounts.deletion import delete_account
from apps.accounts.devices import NEW_SIGN_IN, WaitingNoticesFailed, send_sign_in_alert
from apps.accounts.models import NewDeviceNotice, User
from apps.accounts.tasks import send_waiting_device_notices
from apps.accounts.tests.factories import UserFactory
from apps.clubs.tests.factories import verify_login_address
from apps.emails.models import QueuedEmail
from apps.emails.rendering import utc_minute
from apps.emails.services import queue_email
from apps.emails.tests.hygiene import (
    assert_clean_message,
    assert_links_only_to_the_web_app,
)

pytestmark = pytest.mark.django_db

HOUR = timedelta(hours=1)


def _player() -> User:
    """An Account with a verified login address, as one that signs in has."""
    account: User = verify_login_address(UserFactory.create())
    return account


def _sign_in(account: User, client: Any = "browser", at: Any = None) -> None:
    send_sign_in_alert(account.pk, client, (at or timezone.now()).isoformat())


def _emails() -> list[QueuedEmail]:
    """The new sign-in emails queued, oldest first (no callback runs here)."""
    return list(QueuedEmail.objects.filter(template=NEW_SIGN_IN).order_by("pk"))


def _an_hour_passes() -> None:
    for notice in NewDeviceNotice.objects.all():
        assert notice.last_sent_at is not None
        notice.last_sent_at -= HOUR
        notice.save()


def test_the_task_sends_one_email_for_every_sign_in_that_waited() -> None:
    account = _player()
    first_waiting = timezone.now() - timedelta(minutes=50)
    _sign_in(account)
    _sign_in(account, "app", first_waiting)
    for _ in range(3):
        _sign_in(account)
    _an_hour_passes()

    assert send_waiting_device_notices() == 1

    _, email = _emails()
    for part in (email.body, email.html):
        assert "4 times" in part
        assert utc_minute(first_waiting) in part
    notice = NewDeviceNotice.objects.get()
    assert (notice.waiting, notice.first_waiting_at) == (0, None)
    assert send_waiting_device_notices() == 0
    assert len(_emails()) == 2


def test_one_sign_in_that_waited_gets_the_usual_email() -> None:
    account = _player()
    at = timezone.now() - timedelta(minutes=50)
    _sign_in(account)
    _sign_in(account, "app", at)
    _an_hour_passes()

    send_waiting_device_notices()

    _, email = _emails()
    assert "from the OPEN app" in email.body
    assert utc_minute(at) in email.body
    assert "times" not in email.body


def test_nothing_goes_out_before_the_hour_is_over() -> None:
    account = _player()
    _sign_in(account)
    _sign_in(account)

    assert send_waiting_device_notices() == 0
    assert len(_emails()) == 1
    assert NewDeviceNotice.objects.get().waiting == 1


def test_the_next_sign_in_tells_the_waiting_ones_when_no_task_ran() -> None:
    account = _player()
    for _ in range(3):
        _sign_in(account)
    _an_hour_passes()

    _sign_in(account)

    _, email = _emails()
    assert "3 times" in email.body
    assert NewDeviceNotice.objects.get().waiting == 0


def test_an_email_that_cannot_be_queued_waits_for_the_next_run(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    failing, other = _player(), _player()
    for account in (failing, other):
        _sign_in(account)
        _sign_in(account)
    _an_hour_passes()

    def refuse(message: Any, **kwargs: Any) -> Any:
        if message.to == [failing.email]:
            raise RuntimeError("made-up failure")
        return queue_email(message, **kwargs)

    with monkeypatch.context() as patched:
        patched.setattr(devices, "queue_email", refuse)
        with pytest.raises(WaitingNoticesFailed):
            send_waiting_device_notices()

    assert NewDeviceNotice.objects.get(account=failing).waiting == 1
    assert NewDeviceNotice.objects.get(account=other).waiting == 0
    assert failing.email not in caplog.text
    assert send_waiting_device_notices() == 1


def test_an_inactive_account_gets_nothing() -> None:
    account = _player()
    _sign_in(account)
    _sign_in(account)
    _an_hour_passes()
    User.objects.filter(pk=account.pk).update(is_active=False)

    _sign_in(account)

    assert send_waiting_device_notices() == 0
    assert len(_emails()) == 1


def _account_with_one_waiting() -> User:
    account = _player()
    _sign_in(account)
    _sign_in(account)
    return account


def _change_address(account: User, address: str = "new.address@example.org") -> None:
    account.email = address
    account.save()


def test_the_task_writes_only_to_a_verified_login_address() -> None:
    account = _account_with_one_waiting()
    _an_hour_passes()
    EmailAddress.objects.filter(user=account).update(verified=False)

    assert send_waiting_device_notices() == 0
    assert NewDeviceNotice.objects.get().waiting == 1

    verify_login_address(account)

    assert send_waiting_device_notices() == 1


def test_a_sign_in_after_a_change_of_address_tells_only_itself() -> None:
    account = _account_with_one_waiting()
    old = account.email
    _change_address(account)
    _an_hour_passes()

    _sign_in(account)

    assert [email.to for email in _emails()] == [old, old, account.email]
    assert "times" not in _emails()[-1].body


@pytest.mark.parametrize("why", ["unverified", "inactive"])
def test_an_old_address_that_gets_no_email_leaves_nothing_waiting(why: str) -> None:
    account = _account_with_one_waiting()
    if why == "unverified":
        EmailAddress.objects.filter(user=account).update(verified=False)
    else:
        User.objects.filter(pk=account.pk).update(is_active=False)
        account.refresh_from_db()

    _change_address(account)

    assert len(_emails()) == 1
    assert NewDeviceNotice.objects.get().waiting == 0


def test_a_change_of_case_only_leaves_what_waits() -> None:
    account = _account_with_one_waiting()

    _change_address(account, account.email.upper())

    assert len(_emails()) == 1
    assert NewDeviceNotice.objects.get().waiting == 1


def test_an_email_that_cannot_be_queued_never_stops_a_change_of_address(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    account = _account_with_one_waiting()
    old = account.email

    def refuse(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError(f"made-up failure for {old}")

    with monkeypatch.context() as patched:
        patched.setattr(devices, "queue_email", refuse)
        _change_address(account)

    account.refresh_from_db()
    assert account.email == "new.address@example.org"
    assert NewDeviceNotice.objects.get().waiting == 1
    assert "(RuntimeError)" in caplog.text
    assert old not in caplog.text


@pytest.mark.parametrize(
    ("values", "told"),
    [
        ({}, 1),
        ({"is_active": False}, 0),
        ({"email": f"{DELETED_EMAIL_PREFIX}1@{DELETED_EMAIL_DOMAIN}"}, 0),
    ],
    ids=["active", "inactive", "deleted"],
)
def test_a_late_sign_in_is_told_only_for_an_account_in_use(
    values: dict[str, Any], told: int
) -> None:
    account = _player()
    old = account.email
    User.objects.filter(pk=account.pk).update(
        **{"email": "new.address@example.org", **values}
    )

    send_sign_in_alert(account.pk, "browser", timezone.now().isoformat(), address=old)

    assert [email.to for email in _emails()] == [old] * told


def test_a_sign_in_typed_in_another_case_is_counted() -> None:
    account = _player()
    at = timezone.now().isoformat()

    for _ in range(2):
        send_sign_in_alert(account.pk, "browser", at, address=account.email.upper())

    assert len(_emails()) == 1
    assert NewDeviceNotice.objects.get().waiting == 1


def test_a_late_sign_in_that_cannot_be_queued_logs_no_address(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    account = _player()
    old = account.email
    _change_address(account)

    def refuse(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError(f"made-up failure for {old}")

    monkeypatch.setattr(devices, "queue_email", refuse)
    send_sign_in_alert(account.pk, "browser", timezone.now().isoformat(), address=old)

    assert "(RuntimeError)" in caplog.text
    assert old not in caplog.text
    assert not NewDeviceNotice.objects.filter(waiting__gt=0).exists()


def test_a_row_that_never_had_an_email_goes_once_nothing_waits() -> None:
    NewDeviceNotice.objects.create(account=_player())
    waiting = NewDeviceNotice.objects.create(
        account=UserFactory.create(),
        waiting=1,
        first_waiting_at=timezone.now(),
        first_waiting_client="browser",
    )

    assert send_waiting_device_notices() == 0

    assert list(NewDeviceNotice.objects.all()) == [waiting]


def test_a_row_goes_a_day_after_its_last_email_unless_something_waits() -> None:
    idle, recent, waiting = (_player() for _ in range(3))
    for account in (idle, recent, waiting):
        _sign_in(account)
    _sign_in(waiting)
    User.objects.filter(pk=waiting.pk).update(is_active=False)
    NewDeviceNotice.objects.exclude(account=recent).update(
        last_sent_at=timezone.now() - timedelta(days=1, minutes=1)
    )

    send_waiting_device_notices()

    assert set(NewDeviceNotice.objects.values_list("account_id", flat=True)) == {
        recent.pk,
        waiting.pk,
    }


def test_account_deletion_deletes_the_row() -> None:
    account = _player()
    _sign_in(account)

    delete_account(account, actor=account)

    assert not NewDeviceNotice.objects.exists()


def test_the_email_about_several_is_clean() -> None:
    account = _player()

    message = devices.render_sign_in_alert(
        account, client="browser", at=timezone.now(), count=12
    )

    assert_clean_message(message)
    assert_links_only_to_the_web_app(str(message.body))
    assert account.email not in str(message.body)


def test_the_task_runs_every_ten_minutes_on_the_email_queue() -> None:
    entry = settings.CELERY_BEAT_SCHEDULE["send-waiting-device-notices"]
    name = send_waiting_device_notices.name

    assert entry["task"] == name
    assert settings.CELERY_TASK_ROUTES[name] == {"queue": "email"}
    assert entry["schedule"] == crontab(minute="*/10")
