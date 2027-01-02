"""Sign-ins that wait for an email are told to the login address they were
made with, when that address changes (ADR 0047). Made-up data only.
"""

from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import pytest
from allauth.account.models import EmailAddress
from django.core import mail
from django.core.cache import cache
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import NewDeviceNotice
from apps.accounts.tasks import send_waiting_device_notices
from apps.accounts.tests.factories import UserFactory
from apps.accounts.tests.headless import (
    APP,
    BROWSER,
    PASSWORD,
    VERIFY_PREFIX,
    HeadlessSession,
    key_from_link,
    link_in_last_mail,
    post,
)

pytestmark = pytest.mark.django_db

OLD = "waiting.old@example.org"
NEW = "waiting.new@example.org"


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    """allauth's sign-in limits use the cache; each test stays within them."""
    cache.clear()
    yield
    cache.clear()


def _told(address: str) -> list[str]:
    """The new sign-in emails to ``address``, oldest first."""
    return [
        str(message.body)
        for message in mail.outbox
        if message.to == [address] and "New sign-in" in str(message.subject)
    ]


def _account_with_waiting_sign_ins(base: str) -> Any:
    """An Account with one sign-in told and two that wait."""
    account = UserFactory.create(email=OLD, password=PASSWORD)
    EmailAddress.objects.create(user=account, email=OLD, primary=True, verified=True)
    # An Account's first sign-in tells nothing.
    for _ in range(4):
        assert HeadlessSession(base).login(OLD).status_code == 200
    assert len(_told(OLD)) == 1
    assert NewDeviceNotice.objects.get().waiting == 2
    return account


def _the_task_runs_after_an_hour(captured: Any) -> None:
    NewDeviceNotice.objects.update(last_sent_at=timezone.now() - timedelta(hours=1))
    with captured(execute=True):
        send_waiting_device_notices()


@pytest.mark.parametrize("base", [BROWSER, APP], ids=["browser", "app"])
def test_a_player_who_changes_address_is_told_at_the_old_one(
    base: str, django_capture_on_commit_callbacks: Any
) -> None:
    account = _account_with_waiting_sign_ins(base)
    session = HeadlessSession(base)
    # The third that waits.
    assert session.login(OLD).status_code == 200
    assert session.reauthenticate().status_code == 200
    added = session.post("account/email", {"email": NEW})
    assert added.status_code == 200, added.content
    key = key_from_link(link_in_last_mail(VERIFY_PREFIX), VERIFY_PREFIX)
    post(
        session.client, f"{base}/auth/email/verify", {"key": key}, **session._headers()
    )

    account.refresh_from_db()
    assert account.email == NEW
    [_, waited] = _told(OLD)
    assert "3 times" in waited
    _the_task_runs_after_an_hour(django_capture_on_commit_callbacks)
    assert len(_told(OLD)) == 2
    assert _told(NEW) == []


def test_an_address_staff_change_is_told_at_the_old_one(
    django_capture_on_commit_callbacks: Any,
) -> None:
    account = _account_with_waiting_sign_ins(BROWSER)
    staff = Client()
    staff.force_login(UserFactory.create(is_staff=True, is_superuser=True))

    response = staff.post(
        reverse("admin:accounts_user_change", args=[account.pk]),
        {
            "email": NEW,
            "is_active": "on",
            "date_joined_0": "2026-01-01",
            "date_joined_1": "00:00:00",
            "last_login_0": "",
            "last_login_1": "",
        },
    )

    assert response.status_code == 302
    [_, waited] = _told(OLD)
    assert "2 times" in waited
    EmailAddress.objects.update_or_create(
        user=account, email=NEW, defaults={"verified": True, "primary": True}
    )
    _the_task_runs_after_an_hour(django_capture_on_commit_callbacks)
    assert _told(NEW) == []
