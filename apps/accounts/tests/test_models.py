import re

import pytest
from django.conf import settings
from django.contrib.auth import authenticate, get_user_model
from django.core.exceptions import FieldDoesNotExist, ValidationError
from django.db import IntegrityError, transaction

import apps.accounts
from apps.accounts.models import User

pytestmark = pytest.mark.django_db

PASSWORD = "correct-horse-battery-staple-42"


def test_auth_user_model_setting() -> None:
    assert settings.AUTH_USER_MODEL == "accounts.User"


def test_accounts_app_is_installed() -> None:
    assert "apps.accounts" in settings.INSTALLED_APPS


def test_get_user_model_returns_accounts_user() -> None:
    assert get_user_model() is User


def test_app_documents_that_player_profile_data_is_not_on_user() -> None:
    doc = apps.accounts.__doc__.lower()
    assert "player" in doc
    assert "profile" in doc


def test_removed_fields_do_not_exist(subtests: pytest.Subtests) -> None:
    for name in ("username", "first_name", "last_name"):
        with subtests.test(field=name), pytest.raises(FieldDoesNotExist):
            User._meta.get_field(name)


def test_email_is_the_username_field() -> None:
    assert User.USERNAME_FIELD == "email"
    assert User.EMAIL_FIELD == "email"
    assert User.REQUIRED_FIELDS == []


def test_email_is_required() -> None:
    assert not User._meta.get_field("email").blank


def test_create_user_without_email_raises() -> None:
    with pytest.raises(ValueError, match=re.escape("An email address is required.")):
        User.objects.create_user("", password=PASSWORD)


def test_create_user_with_none_email_raises() -> None:
    with pytest.raises(ValueError, match=re.escape("An email address is required.")):
        User.objects.create_user(None, password=PASSWORD)


def test_full_clean_with_blank_email_raises() -> None:
    user = User(email="")
    user.set_password(PASSWORD)
    with pytest.raises(ValidationError) as error:
        user.full_clean()
    assert "email" in error.value.message_dict


def test_create_user_stores_email_lowercased() -> None:
    user = User.objects.create_user(" Ann@Example.ORG ", password=PASSWORD)
    user.refresh_from_db()
    assert user.email == "ann@example.org"
    assert user.check_password(PASSWORD)
    assert not user.is_staff
    assert not user.is_superuser
    assert user.is_active


def test_create_superuser_sets_flags() -> None:
    user = User.objects.create_superuser("root@example.com", password=PASSWORD)
    assert user.is_staff
    assert user.is_superuser


def test_create_superuser_rejects_false_flags(subtests: pytest.Subtests) -> None:
    for flag in ("is_staff", "is_superuser"):
        with (
            subtests.test(flag=flag),
            pytest.raises(
                ValueError, match=re.escape(f"Superuser must have {flag}=True.")
            ),
        ):
            User.objects.create_superuser(
                "root@example.com", password=PASSWORD, **{flag: False}
            )


def test_create_superuser_without_email_raises() -> None:
    with pytest.raises(ValueError, match=re.escape("An email address is required.")):
        User.objects.create_superuser("", password=PASSWORD)


def test_get_by_natural_key_is_case_insensitive() -> None:
    user = User.objects.create_user("ann@example.org", password=PASSWORD)
    assert User.objects.get_by_natural_key("ANN@Example.org") == user


def test_authenticate_is_case_insensitive() -> None:
    user = User.objects.create_user("ann@example.org", password=PASSWORD)
    assert authenticate(None, username="ANN@Example.ORG", password=PASSWORD) == user


def test_authenticate_with_wrong_password_fails() -> None:
    User.objects.create_user("ann@example.org", password=PASSWORD)
    assert (
        authenticate(None, username="ann@example.org", password="wrong-password")
        is None
    )


def test_create_user_twice_with_case_variant_raises_integrity_error() -> None:
    User.objects.create_user("ann@example.org", password=PASSWORD)
    with pytest.raises(IntegrityError), transaction.atomic():
        User.objects.create_user("Ann@Example.org", password=PASSWORD)


def test_save_bypassing_manager_with_case_variant_raises_integrity_error() -> None:
    User.objects.create_user("ann@example.org", password=PASSWORD)
    with pytest.raises(IntegrityError), transaction.atomic():
        User(email="Ann@Example.org").save()
    assert User.objects.count() == 1


def test_bulk_create_with_case_variant_raises_integrity_error() -> None:
    User.objects.create_user("ann@example.org", password=PASSWORD)
    with pytest.raises(IntegrityError), transaction.atomic():
        User.objects.bulk_create([User(email="ANN@example.org")])


def test_full_clean_rejects_case_variant() -> None:
    User.objects.create_user("ann@example.org", password=PASSWORD)
    user = User(email="Ann@Example.org")
    user.set_password(PASSWORD)
    with pytest.raises(ValidationError) as error:
        user.full_clean()
    assert "already exists" in str(error.value)


def test_full_clean_normalizes_email() -> None:
    user = User(email="Bea@Example.COM")
    user.set_password(PASSWORD)
    user.full_clean()
    assert user.email == "bea@example.com"
