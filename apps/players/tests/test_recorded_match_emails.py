"""The recorded match email setting, ``recorded_match_emails`` (issue #303).

On for every player. Only the player changes it, through
``PATCH /api/v1/me/player``, and only to a JSON boolean. It turns off one
email and hides nothing, so it is a profile field, not a privacy setting,
and a player aged 13 to 17 has the same choice as an adult. Made-up data
only.
"""

import json
from typing import Any

import pytest
from django.contrib.auth.models import Permission
from django.db import connection
from django.test import Client
from django.urls import reverse

from apps.accounts.deletion import delete_account
from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.exports.builder import build_export
from apps.matches.models import Team
from apps.players.models import Player
from apps.players.services import NotOwnPlayer, update_profile
from apps.players.tests.factories import PlayerFactory
from apps.ratings.tests.builders import saved_match

pytestmark = pytest.mark.django_db

ME_PLAYER = "/api/v1/me/player"
FIELD = "recorded_match_emails"


def _stored(player: Player) -> bool:
    return Player.objects.get(pk=player.pk).recorded_match_emails


def _client(player: Player) -> Client:
    client = Client()
    client.force_login(player.account)
    return client


def _patch(player: Player, body: dict[str, object]) -> Any:
    return _client(player).patch(
        ME_PLAYER, json.dumps(body), content_type="application/json"
    )


def _events() -> list[AuditEvent]:
    return list(AuditEvent.objects.order_by("pk"))


@pytest.mark.parametrize("minor", [False, True])
def test_a_new_player_starts_with_the_emails_on(*, minor: bool) -> None:
    player = PlayerFactory.create(minor=minor)

    assert _stored(player) is True
    assert _client(player).get(ME_PLAYER).json()[FIELD] is True


def test_the_column_is_on_for_a_row_that_does_not_name_it() -> None:
    # The release before this one inserts rows without the column, and the
    # same default fills every existing row.
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT column_default, is_nullable FROM information_schema.columns "
            "WHERE table_name = 'players_player' AND column_name = %s",
            [FIELD],
        )
        assert cursor.fetchone() == ("true", "NO")


@pytest.mark.parametrize("minor", [False, True])
def test_the_player_turns_the_emails_off_and_on(*, minor: bool) -> None:
    player = PlayerFactory.create(minor=minor)

    for value in (False, True):
        response = _patch(player, {FIELD: value})

        assert response.status_code == 200
        assert response.json()[FIELD] is value
        assert _client(player).get(ME_PLAYER).json()[FIELD] is value
        assert _stored(player) is value


def test_a_change_records_one_event_by_field_name() -> None:
    player = PlayerFactory.create()

    _patch(player, {FIELD: False})

    [event] = _events()
    assert event.action == AuditAction.PLAYER_PROFILE_CHANGE
    assert event.actor_user_id == player.account_id
    assert event.target_object_id == str(player.pk)
    assert event.before is None
    assert event.after == {"changed_fields": [FIELD]}


@pytest.mark.parametrize("value", [False, True])
def test_the_stored_value_records_nothing(*, value: bool) -> None:
    player = PlayerFactory.create()
    Player.objects.filter(pk=player.pk).update(recorded_match_emails=value)

    response = _patch(player, {FIELD: value})

    assert response.status_code == 200
    assert response.json()[FIELD] is value
    assert _events() == []


@pytest.mark.parametrize(
    "value", ["false", "made-up-value", 0, 1, 0.0, None, [], {}, [False]]
)
def test_only_a_json_boolean_is_accepted(value: object) -> None:
    player = PlayerFactory.create(city="Madeupville")

    response = _patch(player, {FIELD: value, "city": "Othertown"})

    assert response.status_code == 422
    body = response.json()
    [error] = body["errors"]
    assert error["field"] == f"body.{FIELD}"
    assert "made-up-value" not in response.content.decode()
    assert _stored(player) is True
    assert Player.objects.get(pk=player.pk).city == "Madeupville"
    assert _events() == []


def test_null_is_refused_while_the_emails_are_off() -> None:
    player = PlayerFactory.create()
    Player.objects.filter(pk=player.pk).update(recorded_match_emails=False)

    response = _patch(player, {FIELD: None})

    assert response.status_code == 422
    assert [error["message"] for error in response.json()["errors"]] == [
        "Choose on or off."
    ]
    assert _stored(player) is False


def test_a_refused_privacy_change_keeps_the_emails_on() -> None:
    player = PlayerFactory.create(minor=True)

    response = _patch(
        player, {FIELD: False, "privacy": {"search_visibility": "signed_in"}}
    )

    assert response.status_code == 422
    assert _stored(player) is True
    assert _events() == []


def test_it_changes_together_with_a_privacy_setting() -> None:
    player = PlayerFactory.create()

    response = _patch(
        player, {FIELD: False, "privacy": {"stats_visibility": "private"}}
    )

    assert response.status_code == 200
    assert response.json()[FIELD] is False
    assert response.json()["privacy"]["stats_visibility"] == "private"
    assert [event.action for event in _events()] == [
        AuditAction.PLAYER_PROFILE_CHANGE,
        AuditAction.PRIVACY_CHANGE,
    ]


def test_it_is_not_a_privacy_setting() -> None:
    player = PlayerFactory.create()

    assert _patch(player, {"privacy": {FIELD: False}}).status_code == 422
    assert FIELD not in _client(player).get(ME_PLAYER).json()["privacy"]


def test_only_the_player_changes_it() -> None:
    player = PlayerFactory.create()

    with pytest.raises(NotOwnPlayer):
        update_profile(
            player=player, actor=UserFactory.create(), changes={FIELD: False}
        )

    assert _stored(player) is True


def test_no_other_view_of_the_player_shows_it() -> None:
    player = PlayerFactory.create()
    other = PlayerFactory.create()
    url = f"/api/v1/players/{player.public_code}"

    for viewer in (player, other):
        response = _client(viewer).get(url)
        assert response.status_code == 200
        assert FIELD not in response.content.decode()


def test_the_data_export_profile_has_it() -> None:
    player = PlayerFactory.create()
    Player.objects.filter(pk=player.pk).update(recorded_match_emails=False)

    profile = build_export(player.account).profile

    assert profile is not None
    assert profile.recorded_match_emails is False


def test_account_deletion_sets_a_kept_player_back_to_the_default() -> None:
    player = PlayerFactory.create()
    others = [PlayerFactory.create() for _ in range(3)]
    saved_match(players={Team.A: [player, others[0]], Team.B: others[1:]})
    Player.objects.filter(pk=player.pk).update(recorded_match_emails=False)

    delete_account(player.account, actor=player.account)

    assert _stored(player) is True


def test_support_sees_it_read_only_in_the_player_admin() -> None:
    player = PlayerFactory.create()
    staff = UserFactory.create(is_staff=True)
    staff.user_permissions.add(
        Permission.objects.get(
            content_type__app_label="players", codename="view_player"
        )
    )
    client = Client()
    client.force_login(staff)

    page = client.get(reverse("admin:players_player_change", args=[player.pk]))

    content = page.content.decode()
    assert page.status_code == 200
    assert "field-recorded_match_emails" in content
    assert f'name="{FIELD}"' not in content
