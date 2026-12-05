"""The signup hold stored with a new Account (issue #476, ADR 0094).

Sign-up keeps its details in a ``players.SignupHold`` row until the Player
exists, so a player never enters them twice. Made-up data only.
"""

from io import StringIO

import pytest
from cryptography.fernet import Fernet
from django.core.management import call_command
from django.db import connection
from django.test import override_settings

from apps.accounts.tests.factories import UserFactory
from apps.encryption.keys import is_token
from apps.players.models import SignupHold
from apps.players.signup import (
    SignupDetails,
    delete_signup_hold,
    store_signup_hold,
    stored_signup_details,
)

pytestmark = pytest.mark.django_db

DETAILS = SignupDetails(
    birth_year=1987,
    birth_month=11,
    gender_division="womens",
    first_name="Zyqworth",
    last_name="Madeupson",
    city="Lakeview",
    region="Oregon",
)


def test_str_names_the_row_only() -> None:
    hold = store_signup_hold(UserFactory.create(), DETAILS)

    assert str(hold) == f"Signup hold {hold.pk}"


def test_identifying_columns_are_encrypted_at_rest() -> None:
    hold = store_signup_hold(UserFactory.create(), DETAILS)

    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT first_name, last_name, birth_year, birth_month, gender_division "
            "FROM players_signuphold WHERE id = %s",
            [hold.pk],
        )
        row = cursor.fetchone()
    assert row is not None
    for value in row:
        assert isinstance(value, str)
        assert is_token(value)
    joined = " ".join(row)
    for plain in ("Zyqworth", "Madeupson", "1987", "womens"):
        assert plain not in joined
    assert "11" not in row


def test_stored_details_read_back_what_was_stored() -> None:
    account = UserFactory.create()
    store_signup_hold(account, DETAILS)

    assert stored_signup_details(account) == DETAILS


def test_stored_details_are_none_without_a_row() -> None:
    assert stored_signup_details(UserFactory.create()) is None


def test_delete_removes_only_the_accounts_row() -> None:
    account, other = UserFactory.create(), UserFactory.create()
    store_signup_hold(account, DETAILS)
    store_signup_hold(other, DETAILS)

    assert delete_signup_hold(account) is True
    assert delete_signup_hold(account) is False

    assert not SignupHold.objects.filter(account=account).exists()
    assert SignupHold.objects.filter(account=other).exists()


def test_reencrypt_fields_moves_the_row_to_the_newest_key() -> None:
    old, new = Fernet.generate_key().decode(), Fernet.generate_key().decode()
    with override_settings(FIELD_ENCRYPTION_KEYS=[old]):
        account = UserFactory.create()
        hold = store_signup_hold(account, DETAILS)

    out = StringIO()
    with override_settings(FIELD_ENCRYPTION_KEYS=[new, old]):
        call_command("reencrypt_fields", stdout=out)

    assert "players.SignupHold: 1 rows re-encrypted." in out.getvalue().splitlines()
    assert "Zyqworth" not in out.getvalue()
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT first_name FROM players_signuphold WHERE id = %s", [hold.pk]
        )
        row = cursor.fetchone()
    assert row is not None
    Fernet(new.encode()).decrypt(row[0].encode())
    with override_settings(FIELD_ENCRYPTION_KEYS=[new]):
        assert stored_signup_details(account) == DETAILS
