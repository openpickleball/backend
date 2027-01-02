"""The admin's token and grant pages are for reading, and only a superuser
revokes there (#978).

Staff with every permission on the model, and superusers, open an access
token, a refresh token, a grant, and an ID token, and change nothing of
one. The revoke actions on access and refresh tokens are a superuser's.
Made-up data only.
"""

from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pytest
from django.contrib.auth.models import Permission
from django.db.models import Model
from django.test import Client
from django.urls import reverse
from django.utils import timezone
from oauth2_provider.models import (
    get_access_token_model,
    get_grant_model,
    get_id_token_model,
    get_refresh_token_model,
    set_token_value,
)

from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.partners.tests.factories import PartnerApplicationFactory

pytestmark = pytest.mark.django_db


def _values() -> dict[str, Any]:
    return {
        "application": PartnerApplicationFactory.create(),
        "user": UserFactory.create(),
    }


def _access_token() -> Model:
    token: Model = get_access_token_model()(
        **_values(), expires=timezone.now() + timedelta(hours=1), scope="profile:read"
    )
    set_token_value(token, "made-up-access-token")
    token.save()
    return token


def _refresh_token() -> Model:
    token: Model = get_refresh_token_model()(**_values())
    set_token_value(token, "made-up-refresh-token")
    token.save()
    return token


def _grant() -> Model:
    grant: Model = get_grant_model().objects.create(
        **_values(),
        code="made-up-authorization-code",
        expires=timezone.now() + timedelta(hours=1),
        redirect_uri="https://app.example.org/callback",
        scope="profile:read",
    )
    return grant


def _id_token() -> Model:
    token: Model = get_id_token_model().objects.create(
        **_values(), expires=timezone.now() + timedelta(hours=1)
    )
    return token


RECORDS = pytest.mark.parametrize(
    "make",
    [_access_token, _refresh_token, _grant, _id_token],
    ids=["access_token", "refresh_token", "grant", "id_token"],
)
TOKENS = pytest.mark.parametrize(
    "make", [_access_token, _refresh_token], ids=["access_token", "refresh_token"]
)


def _superuser(model: type[Model]) -> Client:
    client = Client()
    client.force_login(UserFactory.create(is_staff=True, is_superuser=True))
    return client


def _staff(model: type[Model]) -> Client:
    """Staff with every permission on ``model``."""
    account = UserFactory.create(is_staff=True)
    account.user_permissions.set(
        Permission.objects.filter(
            content_type__app_label=model._meta.app_label,
            content_type__model=model._meta.model_name,
        )
    )
    client = Client()
    client.force_login(account)
    return client


STAFF = pytest.mark.parametrize("who", [_staff, _superuser], ids=["staff", "superuser"])


def _url(record: Model, page: str, *args: Any) -> str:
    meta = record._meta
    return reverse(f"admin:{meta.app_label}_{meta.model_name}_{page}", args=args)


def _row(record: Model) -> dict[str, Any] | None:
    return type(record)._default_manager.filter(pk=record.pk).values().first()


def _revoke(client: Client, record: Model) -> None:
    client.post(
        _url(record, "changelist"),
        {"action": "revoke_tokens", "_selected_action": [record.pk]},
    )


@RECORDS
@STAFF
def test_nobody_changes_a_record(
    make: Callable[[], Model], who: Callable[[type[Model]], Client]
) -> None:
    record = make()
    before = _row(record)
    client = who(type(record))
    url = _url(record, "change", record.pk)
    form = {
        "application": PartnerApplicationFactory.create().pk,
        "user": UserFactory.create().pk,
        "expires_0": "2099-01-01",
        "expires_1": "00:00:00",
        "scope": "ratings:read",
        "redirect_uri": "https://other.example.org/callback",
    }

    page = client.get(url)
    posted = client.post(url, form)

    assert page.status_code == 200
    assert 'name="_save"' not in page.content.decode()
    assert posted.status_code == 403
    assert _row(record) == before


@RECORDS
@STAFF
def test_nobody_adds_or_deletes_a_record(
    make: Callable[[], Model], who: Callable[[type[Model]], Client]
) -> None:
    record = make()
    client = who(type(record))

    added = client.post(_url(record, "add"), {})
    deleted = client.post(_url(record, "delete", record.pk), {"post": "yes"})
    client.post(
        _url(record, "changelist"),
        {"action": "delete_selected", "_selected_action": [record.pk], "post": "yes"},
    )

    assert (added.status_code, deleted.status_code) == (403, 403)
    assert type(record)._default_manager.count() == 1


@TOKENS
def test_staff_who_are_not_superusers_cannot_revoke(make: Callable[[], Model]) -> None:
    record = make()
    before = _row(record)
    client = _staff(type(record))

    page = client.get(_url(record, "changelist"))
    _revoke(client, record)

    assert page.status_code == 200
    assert "revoke_tokens" not in page.content.decode()
    assert _row(record) == before


@TOKENS
def test_a_superuser_revokes_and_an_event_says_so(make: Callable[[], Model]) -> None:
    record = make()
    client = _superuser(type(record))

    page = client.get(_url(record, "changelist"))
    _revoke(client, record)

    assert "revoke_tokens" in page.content.decode()
    row = _row(record)
    assert row is None or row["revoked"] is not None
    event = AuditEvent.objects.get(action=AuditAction.ADMIN_ACTION)
    assert event.target_object_id == str(record.pk)
