"""A provider login's save of an existing provider account locks the
Account, then the row, and refuses a row deleted or moved meanwhile
(#176, ADR 0151).

allauth's ``SocialLogin._lookup_by_socialaccount`` reads the row without
a lock and saves it. Before 65.23, a row a reset, a disconnect, or Account
deletion deleted in between was written again by that save (Django inserts
when its UPDATE matches nothing). Now allauth only updates the row, but its
save alone would still lock the row before the Account, the reverse of
those three, so they could deadlock, and would not see a row that moved.
OPEN's locks and refusals stay, and so do these tests. Made-up data only.
"""

import threading
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from allauth.account.models import EmailAddress
from allauth.socialaccount.models import SocialAccount
from django.db import transaction

from apps.accounts import deletion
from apps.accounts.deletion import delete_account
from apps.accounts.tests.factories import UserFactory
from apps.accounts.tests.headless import BROWSER, PASSWORD, HeadlessSession
from apps.accounts.tests.social import (
    PROVIDER_UID,
    provider_answers,
    redirect_to_provider,
)
from apps.audit import services
from apps.partners.tests.admin_overlap import in_thread, waits_on_a_lock

EMAIL = "locked.lookup@example.org"


def _account(email: str = EMAIL) -> Any:
    account = UserFactory.create(email=email, password=PASSWORD)
    EmailAddress.objects.create(user=account, email=email, primary=True, verified=True)
    return account


def _error(response: Any) -> str | None:
    assert response.status_code == 302, response
    values = parse_qs(urlsplit(response["Location"]).query).get("error")
    return values[0] if values else None


def _signed_in(session: HeadlessSession) -> bool:
    return bool(session.get("auth/session").status_code == 200)


def _between_get_and_save(monkeypatch: pytest.MonkeyPatch, change: Any) -> None:
    """Run ``change(row)`` right after the lookup reads the row, on its own
    connection: the login's transaction rolls back when it is refused."""
    original = SocialAccount.objects.get

    def get(*args: Any, **kwargs: Any) -> Any:
        row = original(*args, **kwargs)
        in_thread(lambda: change(row), []).join(timeout=20)
        return row

    monkeypatch.setattr(SocialAccount.objects, "get", get)


@pytest.mark.django_db(transaction=True)
def test_a_row_deleted_before_the_save_is_not_written_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    account = _account()
    SocialAccount.objects.create(user=account, provider="dummy", uid=str(PROVIDER_UID))
    session = HeadlessSession(BROWSER)
    started = redirect_to_provider(session)
    _between_get_and_save(
        monkeypatch,
        lambda row: SocialAccount.objects.filter(pk=row.pk).delete(),
    )

    response = provider_answers(session, started["Location"])

    assert _error(response) == "permission_denied"
    assert not SocialAccount.objects.exists()
    assert not _signed_in(session)


@pytest.mark.django_db(transaction=True)
def test_a_row_moved_to_another_account_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    account = _account()
    other = _account("other.owner@example.org")
    SocialAccount.objects.create(user=account, provider="dummy", uid=str(PROVIDER_UID))
    session = HeadlessSession(BROWSER)
    started = redirect_to_provider(session)
    _between_get_and_save(
        monkeypatch,
        lambda row: SocialAccount.objects.filter(pk=row.pk).update(user=other),
    )

    response = provider_answers(session, started["Location"])

    assert _error(response) == "permission_denied"
    assert SocialAccount.objects.get().user_id == other.pk
    assert not _signed_in(session)


@pytest.mark.django_db
def test_an_update_outside_a_transaction_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    account = _account()
    row = SocialAccount.objects.create(
        user=account, provider="dummy", uid=str(PROVIDER_UID)
    )
    monkeypatch.setattr(
        transaction,
        "get_connection",
        lambda *args, **kwargs: SimpleNamespace(in_atomic_block=False),
    )

    with pytest.raises(RuntimeError, match="transaction"):
        row.save()


@pytest.mark.django_db(transaction=True)
def test_a_login_during_account_deletion_waits_and_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    account = _account()
    SocialAccount.objects.create(user=account, provider="dummy", uid=str(PROVIDER_UID))
    session = HeadlessSession(BROWSER)
    started = redirect_to_provider(session)
    # Pause the deletion once it holds the Account.
    reached = threading.Event()
    release = threading.Event()
    lock_organizers = deletion._lock_organizers

    def paused_lock_organizers(locked: Any) -> None:
        reached.set()
        assert release.wait(timeout=20)
        lock_organizers(locked)

    monkeypatch.setattr(deletion, "_lock_organizers", paused_lock_organizers)
    monkeypatch.setattr(deletion, "record_event", lambda **kwargs: None)
    monkeypatch.setattr(services, "record_event", lambda **kwargs: None)
    deleted: list[object] = []
    answered: list[object] = []

    deleting = in_thread(
        lambda: delete_account(account, actor=account).account_kept, deleted
    )
    assert reached.wait(timeout=20)
    logging_in = in_thread(
        lambda: provider_answers(session, started["Location"]), answered
    )
    waited = waits_on_a_lock()
    release.set()
    deleting.join(timeout=30)
    logging_in.join(timeout=30)

    assert waited
    assert deleted == [False]
    assert len(answered) == 1
    assert _error(answered[0]) == "permission_denied"
    assert not SocialAccount.objects.exists()
