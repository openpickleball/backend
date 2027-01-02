"""The linked apps operations (issue #77): ``GET /api/v1/me/linked-apps``
and ``DELETE /api/v1/me/linked-apps/{app}``.

A signed-in Account sees only its own linked apps and removes one, here by
its ``client_id`` (by its public id in ``test_linked_app_ids.py``); every
other value is the same 404. Tokens come from the real Log in
with OPEN flow. Made-up data only.
"""

from typing import TYPE_CHECKING, Any

import pytest
from django.core.cache import cache
from django.test import Client

from apps.accounts.tests.headless import csrf_header
from apps.clubs.tests.factories import OrganizerFactory
from apps.partners.models import LinkConsent, PartnerApplication
from apps.partners.scopes import CONSENT_DESCRIPTIONS, Scope
from apps.partners.tests.factories import linking_application
from apps.partners.tests.linking_flow import (
    approve,
    authorize_url,
    consent_handle,
    link_request,
    player_tokens,
    refresh,
    signed_in,
)
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

pytestmark = pytest.mark.django_db

LINKED_APPS = "/api/v1/me/linked-apps"


@pytest.fixture(autouse=True)
def _clear_cache() -> None:
    cache.clear()


@pytest.fixture
def application() -> PartnerApplication:
    return linking_application()


@pytest.fixture
def player() -> Player:
    player: Player = PlayerFactory.create()
    return player


@pytest.fixture
def account(player: Player) -> "_User":
    return player.account


@pytest.fixture
def client(account: "_User") -> Client:
    return signed_in(account)


def _remove(client: Client, client_id: str) -> Any:
    return client.delete(f"{LINKED_APPS}/{client_id}", headers=csrf_header(client))


def test_the_list_shows_each_linked_app(
    application: PartnerApplication, account: "_User", client: Client
) -> None:
    organizer = OrganizerFactory.create()
    owned = linking_application(organizer=organizer)
    player_tokens(application, account)
    player_tokens(owned, account, scope="profile:read")

    response = client.get(LINKED_APPS)

    assert response.status_code == 200, response.content
    assert "no-store" in response["Cache-Control"]
    first, second = response.json()
    assert first["application"] == application.client_id
    assert first["name"] == application.name
    assert first["owner"] == {"kind": "platform", "organizer": None, "name": None}
    assert first["scopes"] == [
        {
            "scope": "profile:read",
            "description": CONSENT_DESCRIPTIONS[Scope.PROFILE_READ],
        },
        {
            "scope": "ratings:read",
            "description": CONSENT_DESCRIPTIONS[Scope.RATINGS_READ],
        },
    ]
    assert first["linked_at"]
    assert first["last_used_at"]
    assert second["application"] == owned.client_id
    assert second["owner"] == {
        "kind": "organizer",
        "organizer": organizer.public_code,
        "name": organizer.name,
    }
    assert set(first) == {
        "id",
        "application",
        "name",
        "owner",
        "scopes",
        "linked_at",
        "last_used_at",
    }


def test_another_accounts_apps_are_not_shown(
    application: PartnerApplication, client: Client
) -> None:
    player_tokens(application, PlayerFactory.create().account)

    response = client.get(LINKED_APPS)

    assert response.status_code == 200
    assert response.json() == []


def test_the_list_needs_a_signed_in_account() -> None:
    assert Client().get(LINKED_APPS).status_code == 401


def test_removing_an_app_answers_204_and_ends_its_tokens(
    application: PartnerApplication, account: "_User", client: Client
) -> None:
    tokens = player_tokens(application, account)

    response = _remove(client, application.client_id)

    assert response.status_code == 204, response.content
    assert client.get(LINKED_APPS).json() == []
    me = Client().get(
        "/api/v1/me", headers={"Authorization": f"Bearer {tokens['access_token']}"}
    )
    assert me.status_code == 401
    assert refresh(application, tokens["refresh_token"]).json()["error"] == (
        "invalid_grant"
    )


def test_every_unremovable_client_id_is_the_same_404(
    application: PartnerApplication, client: Client
) -> None:
    other = PlayerFactory.create().account
    player_tokens(application, other)
    unlinked = linking_application()

    answers = [
        _remove(client, client_id)
        for client_id in (
            application.client_id,
            unlinked.client_id,
            "made-up-unknown-client",
            "x" * 300,
        )
    ]

    assert {answer.status_code for answer in answers} == {404}
    assert len({answer.content for answer in answers}) == 1
    assert b"made-up-unknown-client" not in answers[2].content
    assert LinkConsent.objects.filter(account_id=other.pk).exists()


def test_removing_twice_is_404_the_second_time(
    application: PartnerApplication, account: "_User", client: Client
) -> None:
    player_tokens(application, account)
    assert _remove(client, application.client_id).status_code == 204

    assert _remove(client, application.client_id).status_code == 404


def test_removing_needs_the_csrf_token_in_the_browser(
    application: PartnerApplication, account: "_User", client: Client
) -> None:
    player_tokens(application, account)

    response = client.delete(f"{LINKED_APPS}/{application.client_id}")

    assert response.status_code == 403
    assert LinkConsent.objects.filter(account_id=account.pk).exists()


def test_removing_needs_a_signed_in_account(application: PartnerApplication) -> None:
    assert Client().delete(f"{LINKED_APPS}/{application.client_id}").status_code == 401


def test_a_pending_request_made_before_removal_is_gone_after_it(
    application: PartnerApplication, account: "_User", client: Client
) -> None:
    player_tokens(application, account, scope="profile:read")
    # A scope the consent does not cover goes to the consent page.
    handle = consent_handle(client.get(authorize_url(application)))
    assert link_request(client, handle).status_code == 200

    assert _remove(client, application.client_id).status_code == 204

    assert link_request(client, handle).status_code == 404
    assert approve(client, handle).status_code == 404
