"""A stored hold no key decrypts never makes the API answer 500 (#476 review).

``GET /api/v1/me/signup-details`` treats it as absent (the same 404), and
``POST /api/v1/me/player`` treats it as absent too: a replacing body
creates the Player and the row is deleted, and an empty body answers as
with no row. One warning names only the Account's row id and the error
class. Made-up data only.
"""

import logging
from typing import Any

import pytest
from allauth.account.models import EmailAddress
from cryptography.fernet import Fernet
from django.test import Client, override_settings

from apps.accounts.tests.factories import UserFactory
from apps.players.models import Player, SignupHold
from apps.players.signup import SignupDetails, store_signup_hold

pytestmark = pytest.mark.django_db

ME_PLAYER = "/api/v1/me/player"
SIGNUP_DETAILS = "/api/v1/me/signup-details"
BODY = {
    "first_name": "Owner",
    "last_name": "Truename",
    "birth_year": 1979,
    "birth_month": 12,
    "gender_division": "mens",
}


def _verified() -> Any:
    account = UserFactory.create()
    EmailAddress.objects.create(
        user=account, email=account.email, primary=True, verified=True
    )
    return account


def _with_undecryptable_hold() -> Any:
    account = _verified()
    with override_settings(FIELD_ENCRYPTION_KEYS=[Fernet.generate_key().decode()]):
        store_signup_hold(
            account, SignupDetails(1984, 4, "womens", "Made", "Upnorth", "", "")
        )
    return account


def _client(account: Any) -> Client:
    client = Client()
    client.force_login(account)
    return client


def _post(account: Any, data: dict[str, Any]) -> Any:
    return _client(account).post(ME_PLAYER, data, content_type="application/json")


def _warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [
        r.getMessage()
        for r in caplog.records
        if r.name.startswith("apps.players") and r.levelno >= logging.WARNING
    ]


def test_get_answers_the_no_row_404(caplog: pytest.LogCaptureFixture) -> None:
    account = _with_undecryptable_hold()
    without_row = _verified()

    with caplog.at_level(logging.WARNING):
        response = _client(account).get(SIGNUP_DETAILS)

    assert response.status_code == 404
    assert response.json() == _client(without_row).get(SIGNUP_DETAILS).json()
    messages = _warnings(caplog)
    assert len(messages) == 1
    assert "DecryptionError" in messages[0]
    assert str(account.pk) in messages[0]
    assert account.email not in messages[0]


def test_a_replacing_body_creates_the_player_and_deletes_the_row(
    caplog: pytest.LogCaptureFixture,
) -> None:
    account = _with_undecryptable_hold()

    with caplog.at_level(logging.WARNING):
        response = _post(account, BODY)

    assert response.status_code == 201, response.content
    player = Player.objects.get()
    assert (player.first_name, player.last_name) == ("Owner", "Truename")
    assert not SignupHold.objects.exists()
    for message in _warnings(caplog):
        assert account.email not in message


def test_an_empty_body_answers_as_with_no_row() -> None:
    account = _with_undecryptable_hold()
    without_row = _verified()

    response = _post(account, {})

    expected = _post(without_row, {})
    assert response.status_code == expected.status_code == 422
    assert response.json() == expected.json()
    assert not Player.objects.exists()
