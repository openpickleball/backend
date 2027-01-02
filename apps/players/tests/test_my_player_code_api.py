"""``GET /api/v1/me/player-code``: the signed-in player's own OPEN Code and
profile address, and nothing else (issue #946, ADR 0159, ADR 0192). Made-up
data only.
"""

from typing import Any

import pytest
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext

from apps.accounts.tests.factories import UserFactory
from apps.players.tests.factories import PlayerFactory
from config.api import api

pytestmark = pytest.mark.django_db

URL = "/api/v1/me/player-code"


def _signed_in(account: Any) -> Client:
    client = Client()
    client.force_login(account)
    return client


def test_it_answers_with_the_code_and_the_address_only(settings: Any) -> None:
    settings.OPEN_PUBLIC_PROFILE_URL = "https://profiles.example.org/p/"
    PlayerFactory.create()
    player = PlayerFactory.create()

    response = _signed_in(player.account).get(URL)

    assert response.status_code == 200
    assert response.json() == {
        "player": player.public_code,
        "profile_url": f"https://profiles.example.org/p/{player.public_code}",
    }
    assert "no-store" in response["Cache-Control"]
    assert "private" in response["Cache-Control"]


def test_it_reads_no_personal_field() -> None:
    client = _signed_in(PlayerFactory.create().account)

    with CaptureQueriesContext(connection) as queries:
        assert client.get(URL).status_code == 200

    sql = [query["sql"] for query in queries if "players_player" in query["sql"]]
    assert len(sql) == 1
    for name in ("first_name", "last_name", "birth_", "gender", "display_name"):
        assert name not in sql[0]


def test_an_account_with_no_player_gets_404() -> None:
    response = _signed_in(UserFactory.create()).get(URL)

    assert response.status_code == 404
    assert response.json()["code"] == "not_found"


def test_signed_out_gets_401() -> None:
    assert Client().get(URL).status_code == 401


def test_the_document_names_the_operation() -> None:
    operation = api.get_openapi_schema()["paths"][URL]["get"]

    assert operation["operationId"] == "get_my_player_code"
