"""Regression tests for review finding W1 on issue #3 (round R6).

Django's EmailValidator checks the raw value, but clean() stores the
NFKC-normalized value. U+FB00 (LATIN SMALL LIGATURE FF) becomes "ff", so a
62-character label plus the ligature is a valid raw label of 63 characters
that becomes an invalid stored label of 64. The rule is now: normalize,
then validate the normalized value.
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
FORMAT_MESSAGE = "Enter a valid email address."
# Raw first domain label: 63 characters (valid). Normalized: 64 (invalid).
EXPANDS_INVALID = "a@" + "ﬀ" + "b" * 62 + ".com"
LONG_S = "inſo@example.org"  # U+017F LATIN SMALL LETTER LONG S


def test_fixture_label_lengths() -> None:
    raw_label = EXPANDS_INVALID.split("@")[1].split(".")[0]
    normalized = User.objects.normalize_email(EXPANDS_INVALID)
    assert len(raw_label) == 63
    assert len(normalized.split("@")[1].split(".")[0]) == 64


def test_full_clean_rejects_address_whose_normalized_form_is_malformed() -> None:
    user = User(email=EXPANDS_INVALID)
    user.set_password(PASSWORD)
    with pytest.raises(ValidationError) as error:
        user.full_clean()
    assert FORMAT_MESSAGE in error.value.message_dict["email"]


def test_create_user_rejects_address_whose_normalized_form_is_malformed() -> None:
    with pytest.raises(ValueError, match=re.escape(FORMAT_MESSAGE)):
        User.objects.create_user(EXPANDS_INVALID, password=PASSWORD)
    assert User.objects.count() == 0


def test_createsuperuser_noinput_rejects_it() -> None:
    with pytest.raises(CommandError, match=re.escape(FORMAT_MESSAGE)):
        call_command(
            "createsuperuser",
            interactive=False,
            email=EXPANDS_INVALID,
            stdout=StringIO(),
            stderr=StringIO(),
        )
    assert User.objects.count() == 0


def test_create_user_rejects_malformed_address() -> None:
    with pytest.raises(ValueError, match=re.escape(FORMAT_MESSAGE)):
        User.objects.create_user("not an email", password=PASSWORD)
    assert User.objects.count() == 0


def test_raw_malformed_address_is_reported_once() -> None:
    user = User(email="not an email")
    user.set_password(PASSWORD)
    with pytest.raises(ValidationError) as error:
        user.full_clean()
    assert error.value.message_dict["email"] == [FORMAT_MESSAGE]


def test_long_s_address_is_still_accepted() -> None:
    user = User(email=LONG_S)
    user.set_password(PASSWORD)
    user.full_clean()
    assert user.email == "inso@example.org"
    created = User.objects.create_user(LONG_S, password=PASSWORD)
    assert created.email == "inso@example.org"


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


def test_add_form_rejects_address_whose_normalized_form_is_malformed(
    staff_client: Client,
) -> None:
    response = staff_client.post(
        reverse("admin:accounts_user_add"),
        {
            "email": EXPANDS_INVALID,
            "usable_password": "true",
            "password1": PASSWORD,
            "password2": PASSWORD,
        },
    )
    assert response.status_code == 200
    assertContains(response, FORMAT_MESSAGE)
    assert User.objects.count() == 1
