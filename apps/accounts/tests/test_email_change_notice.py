"""The email change notice to the old address (#420, ADR 0081).

When an Account's login email changes (allauth's headless change of
address, or staff in the admin), one email is queued to the old address
once the change commits: the template ``accounts/email/email_changed``.
It names neither address, holds no link, and tells someone who did not
make the change to contact OPEN's security contact. Nothing goes to an
address that was never verified for the Account, to an inactive Account,
or for a deletion's placeholder address. A confirmed change keeps the
Account's other sessions signed in. Made-up data only.
"""

import logging
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from allauth.account import app_settings as account_settings
from allauth.account.models import EmailAddress
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core import mail
from django.core.cache import cache
from django.core.mail import EmailMultiAlternatives
from django.db import transaction
from django.db.models.signals import post_save
from django.test import Client
from django.urls import reverse

from apps.accounts.deletion import delete_account, deleted_email
from apps.accounts.tests.factories import UserFactory
from apps.accounts.tests.headless import (
    APP,
    BROWSER,
    VERIFY_PREFIX,
    HeadlessSession,
    key_from_link,
    link_in_last_mail,
    post,
    signup,
    verify_from_last_mail,
)
from apps.emails.models import QueuedEmail
from apps.emails.tests.hygiene import assert_clean_message, assert_clean_template
from apps.partners.tests.factories import PartnerApplicationFactory

pytestmark = pytest.mark.django_db

EMAIL_CHANGED = "accounts/email/email_changed"
OLD = "notice.old@example.org"
NEW = "notice.new@example.org"
CONTACT = "security@example.org"
SUBJECT = "Your OPEN login email was changed"
USER_AGENT = "Made-up Browser/7.0"
IP = "203.0.113.42"
TEMPLATES = Path(settings.BASE_DIR) / "templates" / "accounts" / "email"


@pytest.fixture
def queued() -> Iterator[list[tuple[str, str]]]:
    """Every QueuedEmail row created, as (template, recipient)."""
    rows: list[tuple[str, str]] = []

    def record(sender: Any, instance: QueuedEmail, created: bool, **_: Any) -> None:
        if created:
            rows.append((instance.template, instance.to))

    post_save.connect(record, sender=QueuedEmail, dispatch_uid="notice-test")
    yield rows
    post_save.disconnect(sender=QueuedEmail, dispatch_uid="notice-test")


@pytest.fixture(autouse=True)
def _contact(settings: Any) -> None:
    settings.SECURITY_TXT_CONTACT = f"mailto:{CONTACT}"


def _notices(rows: list[tuple[str, str]]) -> list[tuple[str, str]]:
    return [row for row in rows if row[0] == EMAIL_CHANGED]


def _verified_account() -> Any:
    """An Account signed up and verified through the headless API."""
    signup(Client(), APP, OLD)
    verify_from_last_mail(Client(), APP)
    mail.outbox.clear()
    cache.clear()
    return get_user_model()._default_manager.get_by_natural_key(OLD)


def _change_through_allauth(base: str, **confirm_headers: str) -> Any:
    """Sign in, reauthenticate, add NEW, and confirm it with the key from
    its email."""
    session = HeadlessSession(base)
    assert session.login(OLD).status_code == 200
    assert session.reauthenticate().status_code == 200
    added = session.post("account/email", {"email": NEW})
    assert added.status_code == 200, added.content
    key = key_from_link(link_in_last_mail(VERIFY_PREFIX), VERIFY_PREFIX)
    confirm = HeadlessSession(base)
    confirmed = post(
        confirm.client,
        f"{base}/auth/email/verify",
        {"key": key},
        **confirm._headers(),
        **confirm_headers,
    )
    assert confirmed.status_code in (200, 401), confirmed.content
    return confirmed


def _admin_save(client: Client, account: Any, email: str, **extra: str) -> Any:
    data = {
        "email": email,
        "is_active": "on",
        "date_joined_0": "2026-01-01",
        "date_joined_1": "00:00:00",
        "last_login_0": "",
        "last_login_1": "",
        **extra,
    }
    return client.post(reverse("admin:accounts_user_change", args=[account.pk]), data)


def _with_row(email: str, *, verified: bool, **fields: Any) -> Any:
    account = UserFactory.create(email=email, **fields)
    EmailAddress.objects.create(
        user=account, email=email, primary=True, verified=verified
    )
    return account


@pytest.mark.parametrize("base", [APP, BROWSER])
def test_a_headless_change_notifies_the_old_address_once(
    base: str, queued: list[tuple[str, str]]
) -> None:
    account = _verified_account()
    queued.clear()

    _change_through_allauth(base)

    account.refresh_from_db()
    assert account.email == NEW
    assert _notices(queued) == [(EMAIL_CHANGED, OLD)]
    to_old = [m for m in mail.outbox if m.to == [OLD]]
    assert [m.subject for m in to_old] == [SUBJECT]
    # The new address gets only its verification email.
    to_new = [m for m in mail.outbox if m.to == [NEW]]
    assert len(to_new) == 1
    assert "Verify" in str(to_new[0].subject)
    # allauth's own notice stays off, so one email, not two.
    assert account_settings.EMAIL_NOTIFICATIONS is False
    assert [row for row in queued if row[1] == OLD] == [(EMAIL_CHANGED, OLD)]


def test_an_admin_change_notifies_the_old_address(
    queued: list[tuple[str, str]],
) -> None:
    account = _verified_account()
    staff = Client()
    staff.force_login(UserFactory.create(is_staff=True, is_superuser=True))

    response = _admin_save(staff, account, NEW)

    assert response.status_code == 302
    account.refresh_from_db()
    assert account.email == NEW
    assert _notices(queued) == [(EMAIL_CHANGED, OLD)]


def test_the_notice_names_no_address_and_has_no_link() -> None:
    _verified_account()

    _change_through_allauth(
        APP, **{"User-Agent": USER_AGENT, settings.CLIENT_IP_HEADER: IP}
    )

    [message] = [m for m in mail.outbox if m.to == [OLD]]
    assert isinstance(message, EmailMultiAlternatives)
    assert message.subject == SUBJECT
    body = str(message.body)
    html = str(message.alternatives[0][0])
    for text in (str(message.subject), body, html):
        for leaked in (OLD, NEW, IP, USER_AGENT, "Made-up Browser", "testserver"):
            assert leaked not in text
        assert "http" not in text
        assert "href" not in text
    for text in (body, html):
        assert re.search(r"\d{1,2} \w+ \d{4} at \d{2}:\d{2} UTC", text)
        assert "no longer signs in" in text
        assert "there is nothing to do" in text
        assert CONTACT in text
        assert "mailto" not in text
    assert_clean_message(message)


def test_the_templates_are_clean() -> None:
    files = sorted(TEMPLATES.glob("email_changed_*"))

    assert [f.name for f in files] == [
        "email_changed_message.html",
        "email_changed_message.txt",
        "email_changed_subject.txt",
    ]
    for path in files:
        assert_clean_template(path)


def test_creating_an_account_sends_no_notice(
    queued: list[tuple[str, str]],
) -> None:
    _verified_account()
    UserFactory.create(email="notice.fresh@example.org")

    assert _notices(queued) == []


def test_account_deletion_sends_no_notice(
    queued: list[tuple[str, str]], django_capture_on_commit_callbacks: Any
) -> None:
    account = _verified_account()
    # An owned Partner Application keeps the row, so the deletion saves
    # the placeholder address over the verified login.
    PartnerApplicationFactory.create(user=account)

    with django_capture_on_commit_callbacks(execute=True):
        result = delete_account(account, actor=account)

    assert result.account_kept is True
    account.refresh_from_db()
    assert account.email != OLD
    assert _notices(queued) == []


def test_a_change_to_a_placeholder_sends_no_notice(
    queued: list[tuple[str, str]], django_capture_on_commit_callbacks: Any
) -> None:
    account = _with_row(OLD, verified=True)

    with django_capture_on_commit_callbacks(execute=True):
        account.email = deleted_email()
        account.save()

    assert _notices(queued) == []


def test_a_change_from_a_placeholder_sends_no_notice(
    queued: list[tuple[str, str]], django_capture_on_commit_callbacks: Any
) -> None:
    placeholder = deleted_email()
    account = _with_row(placeholder, verified=True)

    with django_capture_on_commit_callbacks(execute=True):
        account.email = NEW
        account.save()

    assert _notices(queued) == []


def test_an_inactive_account_gets_no_notice(
    queued: list[tuple[str, str]], django_capture_on_commit_callbacks: Any
) -> None:
    account = _with_row(OLD, verified=True, is_active=False)

    with django_capture_on_commit_callbacks(execute=True):
        account.email = NEW
        account.save()

    assert _notices(queued) == []


@pytest.mark.parametrize("row", ["unverified", "none", "other address"])
def test_an_old_address_never_verified_gets_no_notice(
    row: str,
    queued: list[tuple[str, str]],
    django_capture_on_commit_callbacks: Any,
) -> None:
    account = UserFactory.create(email=OLD)
    if row == "unverified":
        EmailAddress.objects.create(user=account, email=OLD, primary=True)
    elif row == "other address":
        EmailAddress.objects.create(
            user=account, email="notice.other@example.org", verified=True
        )

    with django_capture_on_commit_callbacks(execute=True):
        account.email = NEW
        account.save()

    assert _notices(queued) == []


def test_a_verified_old_address_gets_a_notice_on_a_plain_save(
    queued: list[tuple[str, str]], django_capture_on_commit_callbacks: Any
) -> None:
    account = _with_row(OLD, verified=True)

    with django_capture_on_commit_callbacks(execute=True):
        account.email = NEW
        account.save()

    assert _notices(queued) == [(EMAIL_CHANGED, OLD)]


def test_a_verified_row_in_another_case_counts(
    queued: list[tuple[str, str]], django_capture_on_commit_callbacks: Any
) -> None:
    account = UserFactory.create(email=OLD)
    EmailAddress.objects.create(
        user=account, email=OLD.upper(), primary=True, verified=True
    )

    with django_capture_on_commit_callbacks(execute=True):
        account.email = NEW
        account.save()

    assert _notices(queued) == [(EMAIL_CHANGED, OLD)]


def test_a_save_that_keeps_the_email_sends_nothing(
    queued: list[tuple[str, str]], django_capture_on_commit_callbacks: Any
) -> None:
    account = _with_row(OLD, verified=True)

    with django_capture_on_commit_callbacks(execute=True):
        account.is_active = True
        account.save()
        account.save(update_fields=["last_login"])

    assert _notices(queued) == []


def test_a_rolled_back_change_queues_nothing(
    queued: list[tuple[str, str]], django_capture_on_commit_callbacks: Any
) -> None:
    account = _with_row(OLD, verified=True)

    def change_then_fail() -> None:
        with transaction.atomic():
            account.email = NEW
            account.save()
            raise RuntimeError("made-up failure after the save")

    with (
        django_capture_on_commit_callbacks(execute=True),
        pytest.raises(RuntimeError),
    ):
        change_then_fail()

    assert _notices(queued) == []
    assert QueuedEmail.objects.filter(template=EMAIL_CHANGED).count() == 0


class MadeUpRenderError(RuntimeError):
    pass


def test_a_failure_is_logged_with_the_class_only_and_keeps_the_change(
    queued: list[tuple[str, str]],
    django_capture_on_commit_callbacks: Any,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    account = _with_row(OLD, verified=True)

    def fail(*args: Any, **kwargs: Any) -> str:
        raise MadeUpRenderError(f"made-up failure for {OLD}")

    monkeypatch.setattr("apps.emails.rendering.render_to_string", fail)

    with (
        caplog.at_level(logging.ERROR),
        django_capture_on_commit_callbacks(execute=True),
    ):
        account.email = NEW
        account.save()

    account.refresh_from_db()
    assert account.email == NEW
    assert _notices(queued) == []
    messages = [r.getMessage() for r in caplog.records]
    assert "Could not queue an email change notice (MadeUpRenderError)." in messages
    for record in caplog.records:
        assert OLD not in record.getMessage()
        assert NEW not in record.getMessage()
        assert record.exc_info is None


@pytest.mark.parametrize("base", [APP, BROWSER])
def test_a_confirmed_change_keeps_the_other_sessions(base: str) -> None:
    _verified_account()
    other = HeadlessSession(base)
    assert other.login(OLD).status_code == 200
    assert other.get("auth/session").status_code == 200

    _change_through_allauth(base)

    assert other.get("auth/session").status_code == 200
    assert other.get("account/email").status_code == 200


def test_a_save_that_only_normalizes_the_case_sends_nothing(
    queued: list[tuple[str, str]], django_capture_on_commit_callbacks: Any
) -> None:
    account = _with_row("repro.a@example.org", verified=True)
    # A raw write stores the address in another case.
    get_user_model()._default_manager.filter(pk=account.pk).update(
        email="Repro.A@example.org"
    )
    account.refresh_from_db()

    with django_capture_on_commit_callbacks(execute=True):
        account.email = "repro.a@example.org"
        account.save()

    assert _notices(queued) == []


def test_a_change_undone_in_the_same_transaction_sends_nothing(
    queued: list[tuple[str, str]], django_capture_on_commit_callbacks: Any
) -> None:
    account = _with_row(OLD, verified=True)

    with django_capture_on_commit_callbacks(execute=True), transaction.atomic():
        account.email = NEW
        account.save()
        account.email = OLD
        account.save()

    account.refresh_from_db()
    assert account.email == OLD
    assert _notices(queued) == []


def test_an_unsaved_inactive_flag_does_not_stop_the_notice(
    queued: list[tuple[str, str]], django_capture_on_commit_callbacks: Any
) -> None:
    account = _with_row(OLD, verified=True)

    with django_capture_on_commit_callbacks(execute=True):
        account.is_active = False
        account.email = NEW
        account.save(update_fields=["email"])

    account.refresh_from_db()
    assert account.is_active
    assert account.email == NEW
    assert _notices(queued) == [(EMAIL_CHANGED, OLD)]
