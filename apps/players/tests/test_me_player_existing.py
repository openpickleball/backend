"""A create for an Account that already has a Player answers 200 (#476).

``POST /api/v1/me/player`` returns the existing Player instead of a 409,
applies a ``home_club`` the body sends as PATCH does, and never changes a
set-once field or anything else. The stored and session holds are
removed. Made-up data only.
"""

from typing import Any

import pytest
from allauth.account.models import EmailAddress
from django.test import Client

from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs.tests.factories import ClubFactory
from apps.players import api as players_api
from apps.players.models import Player, SignupHold
from apps.players.signup import SignupDetails, store_signup_hold
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

ME_PLAYER = "/api/v1/me/player"
CONFLICTING = {
    "first_name": "Another",
    "last_name": "Name",
    "birth_year": 1970,
    "birth_month": 1,
    "gender_division": "mens",
    "city": "Elsewhere",
    "region": "Nowhere",
}


def _account_with_player() -> tuple[Any, Player]:
    account = UserFactory.create()
    EmailAddress.objects.create(
        user=account, email=account.email, primary=True, verified=True
    )
    player = PlayerFactory.create(
        account=account,
        first_name="Robin",
        last_name="Quill",
        birth_year=1985,
        birth_month=3,
        gender_division="womens",
        city="Lakeview",
        region="Oregon",
    )
    return account, player


def _post(account: Any, data: dict[str, Any]) -> Any:
    client = Client()
    client.force_login(account)
    return client.post(ME_PLAYER, data, content_type="application/json")


def _unchanged(player: Player) -> None:
    stored = Player.objects.get(pk=player.pk)
    assert (stored.first_name, stored.last_name) == ("Robin", "Quill")
    assert (stored.birth_year, stored.birth_month) == (1985, 3)
    assert stored.gender_division == "womens"
    assert (stored.city, stored.region) == ("Lakeview", "Oregon")


def test_a_second_create_returns_the_existing_player() -> None:
    account, player = _account_with_player()

    response = _post(account, CONFLICTING)

    assert response.status_code == 200, response.json()
    assert response.json()["code"] == str(player.public_code)
    assert "legal_name" not in response.json()
    assert (response.json()["first_name"], response.json()["last_name"]) == (
        "Robin",
        "Quill",
    )
    assert Player.objects.count() == 1
    _unchanged(player)


def test_set_once_values_are_ignored_and_the_home_club_applied() -> None:
    account, player = _account_with_player()
    club = ClubFactory.create()

    response = _post(account, {**CONFLICTING, "home_club": str(club.public_code)})

    assert response.status_code == 200, response.json()
    assert response.json()["home_club"]["code"] == str(club.public_code)
    assert Player.objects.get(pk=player.pk).home_club_id == club.pk
    _unchanged(player)
    event = AuditEvent.objects.get(action=AuditAction.PLAYER_PROFILE_CHANGE)
    assert event.after == {"changed_fields": ["clubs", "home_club"]}


def test_an_unknown_home_club_gets_the_patch_422() -> None:
    account, player = _account_with_player()

    response = _post(account, {"home_club": "C-ZZZZ-ZZZZ"})

    assert response.status_code == 422
    assert Player.objects.get(pk=player.pk).home_club_id is None


def test_the_stored_hold_is_removed() -> None:
    account, _ = _account_with_player()
    store_signup_hold(
        account, SignupDetails(1985, 3, "womens", "Robin", "Quill", "", "")
    )

    assert _post(account, {}).status_code == 200

    assert not SignupHold.objects.exists()


def test_a_create_that_loses_a_race_returns_the_existing_player(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    account, player = _account_with_player()
    monkeypatch.setattr(players_api, "_has_player", lambda account: False)

    response = _post(account, CONFLICTING)

    assert response.status_code == 200, response.json()
    assert response.json()["code"] == str(player.public_code)
    _unchanged(player)
