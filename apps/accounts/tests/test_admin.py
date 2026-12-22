from typing import TYPE_CHECKING

import pytest
from django.contrib import admin
from django.contrib.auth import get_user_model
from django.test import Client
from django.urls import reverse
from pytest_django.asserts import assertContains, assertNotContains

from apps.accounts.tests.factories import enroll_totp

if TYPE_CHECKING:
    from apps.accounts.models import User as Account

pytestmark = pytest.mark.django_db

PASSWORD = "correct-horse-battery-staple-42"


@pytest.fixture
def superuser() -> "Account":
    account = get_user_model().objects.create_superuser(
        "admin@example.org", password=PASSWORD
    )
    # The admin needs MFA for staff (ADR 0043).
    enroll_totp(account)
    return account


@pytest.fixture
def staff_client(client: Client, superuser: "Account") -> Client:
    """Django's test client, logged in as `superuser`."""
    client.force_login(superuser)
    return client


def add_form_data(email: str, password: str = PASSWORD) -> dict[str, str]:
    return {
        "email": email,
        "usable_password": "true",
        "password1": password,
        "password2": password,
    }


@pytest.mark.usefixtures("staff_client")
def test_user_is_registered() -> None:
    assert admin.site.is_registered(get_user_model())


def test_changelist_renders(staff_client: Client) -> None:
    response = staff_client.get(reverse("admin:accounts_user_changelist"))
    assert response.status_code == 200
    assertContains(response, "admin@example.org")


def test_add_view_renders_email_and_no_username(staff_client: Client) -> None:
    response = staff_client.get(reverse("admin:accounts_user_add"))
    assert response.status_code == 200
    assertContains(response, 'name="email"')
    assertNotContains(response, 'name="username"')


def test_change_view_renders(staff_client: Client, superuser: "Account") -> None:
    response = staff_client.get(
        reverse("admin:accounts_user_change", args=[superuser.pk])
    )
    assert response.status_code == 200
    assertContains(response, 'name="email"')
    assertNotContains(response, 'name="first_name"')


def test_add_form_creates_user_by_email(staff_client: Client) -> None:
    response = staff_client.post(
        reverse("admin:accounts_user_add"),
        add_form_data("New.Account@Example.org"),
    )
    assert response.status_code == 302
    user = get_user_model().objects.get(email="new.account@example.org")
    assert user.check_password(PASSWORD)


def test_add_form_rejects_case_variant_duplicate(staff_client: Client) -> None:
    response = staff_client.post(
        reverse("admin:accounts_user_add"),
        add_form_data("ADMIN@Example.org"),
    )
    assert response.status_code == 200
    assertContains(response, "already exists")
    assert get_user_model().objects.count() == 1


def test_add_form_runs_password_similarity_validator(staff_client: Client) -> None:
    response = staff_client.post(
        reverse("admin:accounts_user_add"),
        add_form_data("similar.person@example.org", "similar.person"),
    )
    assert response.status_code == 200
    assertContains(response, "too similar")
    assert get_user_model().objects.count() == 1
