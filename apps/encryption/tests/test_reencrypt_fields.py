"""``manage.py reencrypt_fields`` rewrites every encrypted value with the
newest key (issue #115, ADR 0046), so an old key can then be removed.
"""

from io import StringIO

import pytest
from allauth.mfa.models import Authenticator
from cryptography.fernet import Fernet, InvalidToken
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.test import override_settings

from apps.accounts.tests.factories import UserFactory, enroll_totp, totp_secret
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

FIRST_NAME, LAST_NAME = "Vexmoor", "Made-up Legal"
NAMES = {"first_name": FIRST_NAME, "last_name": LAST_NAME}


def _key() -> str:
    # Generated at test time: no key is ever committed.
    return Fernet.generate_key().decode()


def _raw_tokens() -> list[str]:
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT first_name, last_name, birth_year, birth_month, gender_division "
            "FROM players_player"
        )
        player_values = [value for row in cursor.fetchall() for value in row]
        cursor.execute("SELECT data->>'secret' FROM mfa_authenticator")
        secrets = [row[0] for row in cursor.fetchall() if row[0] is not None]
    return [*player_values, *secrets]


def _decrypts_with(key: str, token: str) -> bool:
    try:
        Fernet(key).decrypt(token.encode())
    except InvalidToken:
        return False
    return True


def test_rotation_moves_every_value_to_the_newest_key() -> None:
    old, new = _key(), _key()
    with override_settings(FIELD_ENCRYPTION_KEYS=[old]):
        player = PlayerFactory.create(**NAMES, birth_month=4)
        account = UserFactory.create()
        enrollment = enroll_totp(account)
        expected = Player.objects.values_list(
            "first_name", "last_name", "birth_year", "birth_month", "gender_division"
        ).get(pk=player.pk)
        seed = Authenticator.objects.get(user=account, type="recovery_codes")

    out = StringIO()
    with override_settings(FIELD_ENCRYPTION_KEYS=[new, old]):
        call_command("reencrypt_fields", stdout=out)

    assert out.getvalue().splitlines() == [
        "players.Player: 1 rows re-encrypted.",
        "players.SignupHold: 0 rows re-encrypted.",
        "exports.DataExport: 0 rows re-encrypted.",
        "notifications.PushSubscription: 0 rows re-encrypted.",
        "webhooks.WebhookEndpoint: 0 rows re-encrypted.",
        "mfa.Authenticator: 2 rows re-encrypted.",
    ]
    for token in _raw_tokens():
        assert _decrypts_with(new, token)
        assert not _decrypts_with(old, token)
    with override_settings(FIELD_ENCRYPTION_KEYS=[new]):
        assert (
            Player.objects.values_list(
                "first_name",
                "last_name",
                "birth_year",
                "birth_month",
                "gender_division",
            ).get(pk=player.pk)
            == expected
        )
        assert totp_secret(account) == enrollment.secret
        stored = Authenticator.objects.get(pk=seed.pk).data["seed"]
        assert _decrypts_with(new, stored)


def test_rotation_moves_push_subscriptions_to_the_newest_key() -> None:
    from apps.notifications.models import PushSubscription, endpoint_hash

    endpoint = "https://fcm.googleapis.com/fcm/send/made-up-vexmoor"
    old, new = _key(), _key()
    with override_settings(FIELD_ENCRYPTION_KEYS=[old]):
        PushSubscription.objects.create(
            account=UserFactory.create(),
            endpoint=endpoint,
            endpoint_hash=endpoint_hash(endpoint),
            p256dh="made-up-p256dh",
            auth="made-up-auth",
        )

    out = StringIO()
    with override_settings(FIELD_ENCRYPTION_KEYS=[new, old]):
        call_command("reencrypt_fields", stdout=out)

    assert "notifications.PushSubscription: 1 rows re-encrypted." in (
        out.getvalue().splitlines()
    )
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT endpoint, p256dh, auth FROM notifications_pushsubscription"
        )
        tokens = list(cursor.fetchone())
    for token in tokens:
        assert _decrypts_with(new, token)
        assert not _decrypts_with(old, token)
    with override_settings(FIELD_ENCRYPTION_KEYS=[new]):
        assert PushSubscription.objects.get().endpoint == endpoint


def test_rotation_moves_webhook_endpoints_to_the_newest_key() -> None:
    from apps.webhooks.models import WebhookEndpoint
    from apps.webhooks.tests.factories import URL, WebhookEndpointFactory

    old, new = _key(), _key()
    with override_settings(FIELD_ENCRYPTION_KEYS=[old]):
        endpoint = WebhookEndpointFactory.create()

    out = StringIO()
    with override_settings(FIELD_ENCRYPTION_KEYS=[new, old]):
        call_command("reencrypt_fields", stdout=out)

    assert "webhooks.WebhookEndpoint: 1 rows re-encrypted." in (
        out.getvalue().splitlines()
    )
    with override_settings(FIELD_ENCRYPTION_KEYS=[new]):
        stored = WebhookEndpoint.objects.get()
        assert (stored.url, stored.secret) == (URL, endpoint.secret)
        # No previous secret stays no previous secret.
        assert stored.previous_secret is None


def test_output_holds_counts_only() -> None:
    PlayerFactory.create(**NAMES)
    out = StringIO()

    call_command("reencrypt_fields", stdout=out)

    assert FIRST_NAME not in out.getvalue()
    assert LAST_NAME not in out.getvalue()
    assert out.getvalue().splitlines() == [
        "players.Player: 1 rows re-encrypted.",
        "players.SignupHold: 0 rows re-encrypted.",
        "exports.DataExport: 0 rows re-encrypted.",
        "notifications.PushSubscription: 0 rows re-encrypted.",
        "webhooks.WebhookEndpoint: 0 rows re-encrypted.",
        "mfa.Authenticator: 0 rows re-encrypted.",
    ]


def test_a_player_value_no_key_decrypts_fails_naming_the_row_only() -> None:
    with override_settings(FIELD_ENCRYPTION_KEYS=[_key()]):
        player = PlayerFactory.create(**NAMES)

    with (
        override_settings(FIELD_ENCRYPTION_KEYS=[_key()]),
        pytest.raises(CommandError) as caught,
    ):
        call_command("reencrypt_fields", stdout=StringIO())

    message = str(caught.value)
    assert f"players.Player row {player.pk}" in message
    assert FIRST_NAME not in message
    assert LAST_NAME not in message
    assert "gAAAA" not in message


def test_an_authenticator_no_key_decrypts_fails_naming_the_row_only() -> None:
    with override_settings(FIELD_ENCRYPTION_KEYS=[_key()]):
        enroll_totp(UserFactory.create())
    totp = Authenticator.objects.get(type="totp")

    with (
        override_settings(FIELD_ENCRYPTION_KEYS=[_key()]),
        pytest.raises(CommandError) as caught,
    ):
        call_command("reencrypt_fields", stdout=StringIO())

    message = str(caught.value)
    assert "mfa.Authenticator row" in message
    assert str(totp.data["secret"]) not in message
    assert "gAAAA" not in message
