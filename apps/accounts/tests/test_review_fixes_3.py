"""Regression tests for review finding V1 on issue #3 (round R5).

NFKC can expand an address past 254 characters after the raw value has
passed the field's max_length check. U+FB00 (LATIN SMALL LIGATURE FF)
becomes "ff".
"""

import re
from io import StringIO

import pytest
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import Client
from django.urls import reverse
from pytest_django.asserts import assertContains

from apps.accounts.models import User
from apps.accounts.tests.factories import enroll_totp

pytestmark = pytest.mark.django_db

PASSWORD = "correct-horse-battery-staple-42"
LENGTH_MESSAGE = "Email addresses may be at most 254 characters."
FF = "ﬀ"

# 213 raw characters, 413 after NFKC.
EXPANDING = "a@" + ".".join([FF * 25] * 8) + ".com"
# 253 raw characters, exactly 254 after NFKC.
EXPANDS_TO_254 = "a@" + FF + "b" * 61 + "." + "c" * 63 + "." + "d" * 63 + "." + "e" * 60
# Exactly 254 plain ASCII characters.
ASCII_254 = "a@" + "b" * 63 + "." + "c" * 63 + "." + "d" * 63 + "." + "e" * 60


def test_lengths_of_the_fixtures() -> None:
    assert len(EXPANDING) == 213
    assert len(User.objects.normalize_email(EXPANDING)) == 413
    assert len(EXPANDS_TO_254) == 253
    assert len(User.objects.normalize_email(EXPANDS_TO_254)) == 254
    assert len(ASCII_254) == 254


def test_full_clean_rejects_address_that_expands_past_254() -> None:
    user = User(email=EXPANDING)
    user.set_password(PASSWORD)
    with pytest.raises(ValidationError) as error:
        user.full_clean()
    assert LENGTH_MESSAGE in error.value.message_dict["email"]


def test_create_user_rejects_address_that_expands_past_254() -> None:
    with pytest.raises(ValueError, match=re.escape(LENGTH_MESSAGE)):
        User.objects.create_user(EXPANDING, password=PASSWORD)
    assert User.objects.count() == 0


def test_createsuperuser_noinput_reports_length_error() -> None:
    with pytest.raises(CommandError, match=re.escape(LENGTH_MESSAGE)):
        call_command(
            "createsuperuser",
            interactive=False,
            email=EXPANDING,
            stdout=StringIO(),
            stderr=StringIO(),
        )
    assert User.objects.count() == 0


def test_normalized_length_of_exactly_254_is_accepted(
    subtests: pytest.Subtests,
) -> None:
    for email in (EXPANDS_TO_254, ASCII_254):
        with subtests.test(raw_length=len(email)):
            user = User(email=email)
            user.set_password(PASSWORD)
            user.full_clean()
            assert len(user.email) == 254
    User.objects.create_user(EXPANDS_TO_254, password=PASSWORD)
    User.objects.create_user(ASCII_254, password=PASSWORD)
    assert User.objects.count() == 2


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


def test_add_form_rejects_address_that_expands_past_254(staff_client: Client) -> None:
    response = staff_client.post(
        reverse("admin:accounts_user_add"),
        {
            "email": EXPANDING,
            "usable_password": "true",
            "password1": PASSWORD,
            "password2": PASSWORD,
        },
    )
    assert response.status_code == 200
    assertContains(response, LENGTH_MESSAGE)
    assert User.objects.count() == 1
