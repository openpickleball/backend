"""Email addresses are ASCII-only after NFKC normalization (round R3).

Enforced by the field validator, the manager, and a database check
constraint, so lookalike (homoglyph) accounts cannot be created.
"""

import re
from io import StringIO
from unittest import mock

import pytest
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.db import IntegrityError, transaction
from django.http.response import HttpResponseBase
from django.test import Client
from django.urls import reverse
from pytest_django.asserts import assertContains

from apps.accounts.models import User
from apps.accounts.tests.factories import enroll_totp

pytestmark = pytest.mark.django_db

PASSWORD = "correct-horse-battery-staple-42"
ASCII_MESSAGE = "Email addresses may contain only ASCII characters."
DOTLESS = "ınfo@example.org"  # U+0131 LATIN SMALL LETTER DOTLESS I
LONG_S = "inſo@example.org"  # U+017F LATIN SMALL LETTER LONG S, NFKC gives "s"
COMMAND = "django.contrib.auth.management.commands.createsuperuser"


class FakeTTY(StringIO):
    def isatty(self) -> bool:
        return True


def test_full_clean_rejects_non_ascii_email() -> None:
    user = User(email=DOTLESS)
    user.set_password(PASSWORD)
    with pytest.raises(ValidationError) as error:
        user.full_clean()
    assert ASCII_MESSAGE in error.value.message_dict["email"]


def test_full_clean_accepts_long_s_and_folds_it() -> None:
    user = User(email=LONG_S)
    user.set_password(PASSWORD)
    user.full_clean()
    assert user.email == "inso@example.org"


def test_create_user_rejects_non_ascii_email() -> None:
    with pytest.raises(ValueError, match=re.escape(ASCII_MESSAGE)):
        User.objects.create_user(DOTLESS, password=PASSWORD)
    assert User.objects.count() == 0


def test_create_superuser_rejects_non_ascii_email() -> None:
    with pytest.raises(ValueError, match=re.escape(ASCII_MESSAGE)):
        User.objects.create_superuser(DOTLESS, password=PASSWORD)


def test_create_user_accepts_long_s_and_folds_it() -> None:
    user = User.objects.create_user(LONG_S, password=PASSWORD)
    user.refresh_from_db()
    assert user.email == "inso@example.org"


def test_raw_save_of_non_ascii_email_raises_integrity_error() -> None:
    with pytest.raises(IntegrityError), transaction.atomic():
        User(email=DOTLESS).save()


def test_bulk_create_of_non_ascii_email_raises_integrity_error() -> None:
    with pytest.raises(IntegrityError), transaction.atomic():
        User.objects.bulk_create([User(email=DOTLESS)])


def test_update_to_non_ascii_email_raises_integrity_error() -> None:
    user = User.objects.create_user("plain@example.org", password=PASSWORD)
    with pytest.raises(IntegrityError), transaction.atomic():
        User.objects.filter(pk=user.pk).update(email=DOTLESS)


def test_raw_save_of_ascii_email_is_accepted() -> None:
    User(email="Plain.Raw@Example.org").save()
    assert User.objects.count() == 1


@pytest.fixture
def superuser() -> User:
    account = User.objects.create_superuser("admin@example.org", password=PASSWORD)
    # The admin needs MFA for staff (ADR 0043).
    enroll_totp(account)
    return account


@pytest.fixture
def staff_client(client: Client, superuser: User) -> Client:
    """Django's test client, logged in as `superuser`."""
    client.force_login(superuser)
    return client


def post_add(staff_client: Client, email: str) -> HttpResponseBase:
    return staff_client.post(
        reverse("admin:accounts_user_add"),
        {
            "email": email,
            "usable_password": "true",
            "password1": PASSWORD,
            "password2": PASSWORD,
        },
    )


def test_add_form_rejects_non_ascii_email(staff_client: Client) -> None:
    response = post_add(staff_client, DOTLESS)
    assert response.status_code == 200
    assertContains(response, ASCII_MESSAGE)
    assert User.objects.count() == 1


def test_change_form_rejects_non_ascii_email(staff_client: Client) -> None:
    other = User.objects.create_user("other@example.org", password=PASSWORD)
    url = reverse("admin:accounts_user_change", args=[other.pk])
    response = staff_client.post(
        url,
        {
            "email": DOTLESS,
            "is_active": "on",
            "date_joined_0": "2026-01-01",
            "date_joined_1": "00:00:00",
        },
    )
    assert response.status_code == 200
    assertContains(response, ASCII_MESSAGE)
    other.refresh_from_db()
    assert other.email == "other@example.org"


def test_add_form_accepts_long_s_and_folds_it(staff_client: Client) -> None:
    response = post_add(staff_client, LONG_S)
    assert response.status_code == 302
    assert User.objects.filter(email="inso@example.org").exists()


def test_interactive_reprompts_with_ascii_message() -> None:
    prompts: list[str] = []
    answers = iter([DOTLESS, "valid.admin@example.org"])

    def fake_input(prompt: str = "") -> str:
        prompts.append(prompt)
        return next(answers)

    stderr = StringIO()
    with (
        mock.patch(f"{COMMAND}.input", fake_input, create=True),
        mock.patch(f"{COMMAND}.getpass.getpass", return_value=PASSWORD),
    ):
        call_command(
            "createsuperuser",
            interactive=True,
            stdin=FakeTTY(),
            stdout=StringIO(),
            stderr=stderr,
        )
    assert ASCII_MESSAGE in stderr.getvalue()
    assert prompts == ["Email address: ", "Email address: "]
    assert list(User.objects.values_list("email", flat=True)) == [
        "valid.admin@example.org"
    ]
