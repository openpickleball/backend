"""An admin password page whose session ended meanwhile refuses nobody a
permission, so it is not counted (#816).

The page answers 403, as for a missing permission, and was counted as one.
Made-up data only.
"""

from typing import Any

import pytest
from django.contrib.sessions.models import Session
from django.test import Client
from django.urls import reverse

from apps.accounts import admin as accounts_admin
from apps.accounts import social_adapter
from apps.accounts.tests.factories import UserFactory
from config import security_counts
from config.tests.counter_store import CounterStore

pytestmark = pytest.mark.django_db


def _end_session_at(monkeypatch: pytest.MonkeyPatch, module: Any, name: str) -> None:
    """The session ends while the request waits for the Account's lock."""
    lock = getattr(module, name)

    def ended(*args: Any) -> Any:
        Session.objects.all().delete()
        return lock(*args)

    monkeypatch.setattr(module, name, ended)


@pytest.mark.parametrize("page", ["own", "set"])
def test_a_session_that_ended_meanwhile_is_not_counted(
    client: Client,
    counter_store: CounterStore,
    monkeypatch: pytest.MonkeyPatch,
    page: str,
) -> None:
    security_counts.forget()
    client.force_login(UserFactory.create(is_staff=True, is_superuser=True, mfa=True))
    if page == "own":
        _end_session_at(monkeypatch, social_adapter, "lock_account")
        url = reverse("admin:password_change")
    else:
        _end_session_at(monkeypatch, accounts_admin, "lock_accounts")
        target = UserFactory.create()
        url = reverse("admin:auth_user_password_change", args=[target.pk])

    response = client.post(url, {})

    assert response.status_code == 403
    assert counter_store.refusals() == {}
