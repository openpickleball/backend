"""Staff see and change only the admin pages their permissions name (#978).

The models come from the admin site itself, so a new admin page is tested as
soon as it is registered. Made-up data only.
"""

import secrets
from collections.abc import Callable
from datetime import timedelta
from typing import TYPE_CHECKING, Any

import pytest
from django.contrib import admin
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

from apps.accounts.tests.factories import DEFAULT_PASSWORD, UserFactory
from apps.clubs.tests.factories import ClubOrganizerGrantFactory
from apps.events.tests.factories import EventFactory
from apps.partners.tests.factories import (
    ClubApplicationGrantFactory,
    OrganizerApplicationGrantFactory,
    PartnerApplicationFactory,
)

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

pytestmark = pytest.mark.django_db

MODELS = sorted(admin.site._registry, key=lambda model: model._meta.label)
METHODS = ("get", "post")
NEW_PASSWORD = "made-up-Passw0rd-g7h8"


def _staff(*permissions: str) -> Client:
    """A signed-in staff member with only these ``app_label.codename``."""
    account = UserFactory.create(is_staff=True)
    for permission in permissions:
        app_label, codename = permission.split(".")
        account.user_permissions.add(
            Permission.objects.get(content_type__app_label=app_label, codename=codename)
        )
    return _signed_in(account)


def _signed_in(account: "_User") -> Client:
    client = Client()
    client.force_login(account)
    return client


def _url(model: type[Model], page: str, *args: Any) -> str:
    meta = model._meta
    return reverse(f"admin:{meta.app_label}_{meta.model_name}_{page}", args=args)


def _statuses(client: Client, urls: list[str]) -> set[int]:
    return {
        getattr(client, method)(url).status_code for url in urls for method in METHODS
    }


def test_every_model_page_needs_staff_and_the_models_permission() -> None:
    urls = [_url(model, page) for model in MODELS for page in ("changelist", "add")]
    urls += [_url(model, page, 1) for model in MODELS for page in ("change", "delete")]

    assert _statuses(_staff(), urls) == {403}
    assert _statuses(_signed_in(UserFactory.create()), urls) == {404}
    # Sent to the login page.
    assert _statuses(Client(), urls) == {302}


@pytest.mark.parametrize("model", MODELS, ids=lambda model: model._meta.label)
def test_the_view_permission_opens_only_its_own_list(model: type[Model]) -> None:
    meta = model._meta
    client = _staff(f"{meta.app_label}.view_{meta.model_name}")

    opened = {
        other
        for other in MODELS
        if client.get(_url(other, "changelist")).status_code == 200
    }

    assert opened == {model}


# Records other people own.


def _expires() -> Any:
    return timezone.now() + timedelta(hours=1)


def _access_token() -> tuple[Model, str]:
    token = get_access_token_model()(
        application=PartnerApplicationFactory.create(),
        user=UserFactory.create(),
        expires=_expires(),
    )
    set_token_value(token, secrets.token_urlsafe(24))
    token.save()
    return token, _stored(token)


def _refresh_token() -> tuple[Model, str]:
    token = get_refresh_token_model()(
        application=PartnerApplicationFactory.create(), user=UserFactory.create()
    )
    set_token_value(token, secrets.token_urlsafe(24))
    token.save()
    return token, _stored(token)


def _stored(token: Model) -> str:
    """Put a raw value in the token's row, which OPEN itself leaves empty."""
    raw = secrets.token_urlsafe(24)
    type(token)._default_manager.filter(pk=token.pk).update(token=raw)
    return raw


def _grant() -> tuple[Model, str]:
    raw = secrets.token_urlsafe(24)
    grant = get_grant_model().objects.create(
        application=PartnerApplicationFactory.create(),
        user=UserFactory.create(),
        code=raw,
        expires=_expires(),
        redirect_uri="https://app.example.org/callback",
        scope="profile:read",
    )
    return grant, raw


def _id_token() -> Model:
    token: Model = get_id_token_model().objects.create(
        application=PartnerApplicationFactory.create(),
        user=UserFactory.create(),
        expires=_expires(),
    )
    return token


TOKENS = [_access_token, _refresh_token, _grant]


def _refused_everywhere(record: Model) -> None:
    """Staff with no permission open and change nothing of ``record``."""
    model = type(record)
    client = _staff()
    before = model._default_manager.values().get(pk=record.pk)
    urls = [_url(model, page, record.pk) for page in ("change", "delete", "history")]
    urls += [_url(model, "changelist"), _url(model, "add")]

    assert _statuses(client, urls) == {403}

    assert model._default_manager.values().get(pk=record.pk) == before
    assert model._default_manager.count() == 1


@pytest.mark.parametrize("make", TOKENS, ids=lambda make: make.__name__.strip("_"))
def test_a_partner_token_page_needs_its_permission_and_masks_the_token(
    make: Callable[[], tuple[Model, str]],
) -> None:
    record, raw = make()
    meta = record._meta

    _refused_everywhere(record)

    viewer = _staff(f"{meta.app_label}.view_{meta.model_name}")
    for url in (
        _url(type(record), "changelist"),
        _url(type(record), "change", record.pk),
    ):
        page = viewer.get(url)
        assert page.status_code == 200
        shown = page.content.decode()
        assert raw not in shown
        # Only the end of it, so the record's value is on the page.
        assert f"…{raw[-4:]}" in shown


@pytest.mark.parametrize(
    "make",
    [
        _id_token,
        ClubOrganizerGrantFactory.create,
        EventFactory.create,
        OrganizerApplicationGrantFactory.create,
        ClubApplicationGrantFactory.create,
    ],
    ids=["id_token", "club_organizer", "event", "organizer_app", "club_app"],
)
def test_a_record_page_needs_its_permission(make: Callable[[], Model]) -> None:
    record = make()
    meta = record._meta

    _refused_everywhere(record)

    viewer = _staff(f"{meta.app_label}.view_{meta.model_name}")
    opened = viewer.get(_url(type(record), "change", record.pk))
    assert opened.status_code == 200


# Pages that are not a model's own.


def test_autocomplete_needs_the_view_permission_of_the_searched_model() -> None:
    searched = UserFactory.create(email="searched.player@example.org")
    query = {
        "app_label": "clubs",
        "model_name": "organizermember",
        "field_name": "account",
        "term": "searched.player",
    }
    url = reverse("admin:autocomplete")

    for client in (_staff(), _staff("clubs.view_organizer", "clubs.change_organizer")):
        refused = client.get(url, query)
        assert refused.status_code == 403
        assert searched.email not in refused.content.decode()

    found = _staff("accounts.view_user").get(url, query)
    assert found.status_code == 200
    assert [item["text"] for item in found.json()["results"]] == [searched.email]


def test_staff_cannot_set_the_password_of_staff() -> None:
    client = _staff("accounts.view_user", "accounts.change_user")
    data = {
        "password1": NEW_PASSWORD,
        "password2": NEW_PASSWORD,
        "usable_password": "true",
    }

    for power in ({"is_staff": True}, {"is_staff": True, "is_superuser": True}):
        staff = UserFactory.create(**power)
        before = staff.password
        url = reverse("admin:auth_user_password_change", args=[staff.pk])
        assert client.get(url).status_code == 403
        assert client.post(url, data).status_code == 403
        staff.refresh_from_db()
        assert staff.password == before

    # The same request on a player's Account goes through.
    player = UserFactory.create()
    url = reverse("admin:auth_user_password_change", args=[player.pk])
    assert client.post(url, data).status_code == 302
    player.refresh_from_db()
    assert player.check_password(NEW_PASSWORD)


def test_the_password_page_changes_only_the_viewers_own() -> None:
    staff = UserFactory.create(is_staff=True)
    others = [UserFactory.create(is_staff=True), UserFactory.create()]
    before = [other.password for other in others]
    url = reverse("admin:password_change")
    data = {
        "old_password": DEFAULT_PASSWORD,
        "new_password1": NEW_PASSWORD,
        "new_password2": NEW_PASSWORD,
        # The page has no such fields: the Account comes from the session.
        "id": others[0].pk,
        "user": others[0].pk,
        "email": others[0].email,
    }

    assert _signed_in(others[1]).post(url, data).status_code == 404
    signed_out = Client().post(url, data)
    assert signed_out.status_code == 302
    assert signed_out["Location"].startswith(reverse("admin:login"))
    staff.refresh_from_db()
    assert staff.check_password(DEFAULT_PASSWORD)

    assert _signed_in(staff).post(url, data).status_code == 302

    staff.refresh_from_db()
    assert staff.check_password(NEW_PASSWORD)
    for other, password in zip(others, before, strict=True):
        other.refresh_from_db()
        assert other.password == password
