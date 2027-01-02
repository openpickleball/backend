"""The Organizer's platform player ID link operations (#82) at
/api/v1/organizer/organizers/{code}/platform-player-links. Made-up data
only."""

from dataclasses import replace
from typing import Any

import pytest
from allauth.account.authentication import AUTHENTICATION_METHODS_SESSION_KEY
from allauth.mfa.models import Authenticator
from django.test import Client

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory, enroll_totp
from apps.clubs.tests.factories import verified_organizer
from apps.partners.tests.factories import OrganizerApplicationGrantFactory
from apps.platform_links import services
from apps.platform_links.models import PlatformPlayerLink
from apps.platform_links.services import (
    CONFLICT_MESSAGE,
    UNKNOWN_APPLICATION_MESSAGE,
    UNKNOWN_PLAYER_MESSAGE,
)
from apps.platform_links.tests.conftest import PLATFORM_ID, Setup, member_of
from apps.players.tests.factories import PlayerFactory
from apps.public_ids.codes import CodeType, generate

pytestmark = pytest.mark.django_db


def _url(s: Setup, suffix: str = "") -> str:
    return f"/api/v1/organizer/organizers/{s.organizer.public_code}/platform-player-links{suffix}"


def _client(account: User) -> Client:
    client = Client()
    client.force_login(account)
    return client


def _body(s: Setup, **overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "application": s.application.client_id,
        "platform_player_id": PLATFORM_ID,
        "player": s.player.public_code,
    }
    body.update(overrides)
    return body


def _create(client: Client, s: Setup, **overrides: Any) -> Any:
    return client.post(_url(s), _body(s, **overrides), content_type="application/json")


def _confirm(client: Client, s: Setup) -> Any:
    return client.post(
        _url(s, f"/{s.player.public_code}/confirm"),
        {"application": s.application.client_id, "platform_player_id": PLATFORM_ID},
        content_type="application/json",
    )


def test_create_confirm_list_and_remove(setup: Setup) -> None:
    client = _client(setup.member)

    created = _create(client, setup)
    assert created.status_code == 201, created.content
    assert created.json()["confirmed"] is False
    assert created.json()["platform_player_id"] == PLATFORM_ID

    confirmed = _confirm(client, setup)
    assert confirmed.status_code == 200
    assert confirmed.json()["confirmed"] is True

    listed = client.get(_url(setup))
    assert listed.status_code == 200
    (row,) = listed.json()
    assert row["application"] == setup.application.client_id
    assert row["player"] == setup.player.public_code
    assert row["source"] == "organizer_confirmed"
    assert set(row) == {
        "application",
        "player",
        "platform_player_id",
        "source",
        "confirmed",
        "confirmed_at",
        "created_at",
        "superseded",
    }
    assert row["superseded"] is False

    removed = client.delete(
        _url(setup, f"/{setup.player.public_code}")
        + f"?application={setup.application.client_id}"
    )
    assert removed.status_code == 204
    assert not PlatformPlayerLink.objects.exists()


def test_a_non_member_gets_404_like_an_unknown_organizer(setup: Setup) -> None:
    outsider = UserFactory.create()
    enroll_totp(outsider)
    client = _client(outsider)

    refused = _create(client, setup)
    unknown = client.post(
        f"/api/v1/organizer/organizers/{generate(CodeType.ORGANIZER)}/platform-player-links",
        _body(setup),
        content_type="application/json",
    )

    assert refused.status_code == unknown.status_code == 404
    assert refused.json() == unknown.json()
    assert client.get(_url(setup)).status_code == 404


def test_a_member_without_mfa_gets_mfa_required(setup: Setup) -> None:
    Authenticator.objects.filter(user_id=setup.member.pk).delete()
    client = _client(setup.member)

    response = _create(client, setup)

    assert response.status_code == 403
    assert response.json()["code"] == "mfa_required"


def test_unknown_application_and_player_are_fixed_422s(setup: Setup) -> None:
    client = _client(setup.member)

    app = _create(client, setup, application="made-up-client-secretish")
    player = _create(client, setup, player=generate(CodeType.PLAYER))

    assert app.status_code == player.status_code == 422
    assert app.json()["errors"] == [
        {
            "field": "body.application",
            "code": "invalid",
            "message": UNKNOWN_APPLICATION_MESSAGE,
        }
    ]
    assert player.json()["errors"] == [
        {"field": "body.player", "code": "invalid", "message": UNKNOWN_PLAYER_MESSAGE}
    ]
    assert b"made-up-client-secretish" not in app.content


@pytest.mark.parametrize("value", ["", " padded-secret", "bad\x00secret", "x" * 129])
def test_a_bad_platform_id_is_a_422_without_echo(setup: Setup, value: str) -> None:
    response = _create(_client(setup.member), setup, platform_player_id=value)

    assert response.status_code == 422
    assert b"secret" not in response.content


def test_a_control_character_in_the_client_id_is_a_422(setup: Setup) -> None:
    response = _create(_client(setup.member), setup, application="bad\x00secret")

    assert response.status_code == 422
    assert b"secret" not in response.content


def test_a_second_link_for_the_id_or_player_is_409(setup: Setup) -> None:
    client = _client(setup.member)
    assert _create(client, setup).status_code == 201

    again = _create(client, setup, player=PlayerFactory.create().public_code)

    assert again.status_code == 409
    assert again.json()["code"] == "link_exists"
    assert again.json()["message"] == CONFLICT_MESSAGE
    assert PLATFORM_ID.encode() not in again.content


def test_confirm_needs_a_recent_step_up(setup: Setup, settings: Any) -> None:
    client = _client(setup.member)
    assert _create(client, setup).status_code == 201
    session = client.session
    records = session[AUTHENTICATION_METHODS_SESSION_KEY]
    for record in records:
        record["at"] -= settings.ORGANIZER_STEP_UP_SECONDS + 5
    session[AUTHENTICATION_METHODS_SESSION_KEY] = records
    session.save()

    response = _confirm(client, setup)

    assert response.status_code == 403
    assert response.json()["code"] == "reauthentication_required"
    assert PlatformPlayerLink.objects.get().confirmed_at is None


def test_confirm_of_an_unknown_link_is_404(setup: Setup) -> None:
    response = _confirm(_client(setup.member), setup)
    assert response.status_code == 404


def test_remove_of_an_unknown_link_is_404(setup: Setup) -> None:
    response = _client(setup.member).delete(
        _url(setup, f"/{setup.player.public_code}") + "?application=made-up"
    )
    assert response.status_code == 404


def test_another_organizers_member_gets_404_on_confirm_and_delete(
    setup: Setup,
) -> None:
    assert _create(_client(setup.member), setup).status_code == 201
    other = member_of(verified_organizer())
    client = _client(other)

    confirm = _confirm(client, setup)
    delete = client.delete(
        _url(setup, f"/{setup.player.public_code}")
        + f"?application={setup.application.client_id}"
    )

    assert confirm.status_code == delete.status_code == 404
    assert PlatformPlayerLink.objects.get().confirmed_at is None


def test_the_list_shows_a_link_a_players_own_link_superseded(setup: Setup) -> None:
    client = _client(setup.member)
    assert _create(client, setup).status_code == 201
    other = PlayerFactory.create()
    services.link_by_player_token(setup.application, other.account, PLATFORM_ID)

    (row,) = client.get(_url(setup)).json()

    assert row["player"] == setup.player.public_code
    assert row["superseded"] is True


def test_the_list_holds_only_the_organizers_own_links(setup: Setup) -> None:
    """Two Organizers that act for one application each confirm a link."""
    organizer = verified_organizer()
    OrganizerApplicationGrantFactory.create(
        organizer=organizer, application=setup.application
    )
    other = replace(
        setup,
        organizer=organizer,
        member=member_of(organizer),
        player=PlayerFactory.create(),
    )

    for one in (setup, other):
        client = _client(one.member)
        assert _create(client, one).status_code == 201
        assert _confirm(client, one).status_code == 200

    for one in (setup, other):
        listed = _client(one.member).get(_url(one))
        assert listed.status_code == 200
        assert [row["player"] for row in listed.json()] == [one.player.public_code]
