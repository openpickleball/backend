"""The public rating card setting, ``privacy.public_card`` (issue #96, ADR 0140).

Off for every new and existing player. Only a player known to be 18 or
older turns it on, and turning it off always works. ``public_card_shown``
is the one rule that decides whether anyone on the internet may see the
card, and it fails closed. Made-up data only.
"""

import json
from datetime import UTC, datetime
from typing import Any

import pytest
from django.core.exceptions import ValidationError
from django.db import connection
from django.test import Client
from django.utils import timezone

from apps.accounts.deletion import delete_account
from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.matches.models import Team
from apps.players.models import Player, PlayerPrivacy
from apps.players.public_card import is_known_adult, public_card_shown
from apps.players.services import (
    PUBLIC_CARD_FROM_18_MESSAGE,
    create_player,
    update_privacy,
)
from apps.players.tests.factories import PlayerFactory
from apps.ratings.tests.builders import saved_match

pytestmark = pytest.mark.django_db

ME_PLAYER = "/api/v1/me/player"


def _at(monkeypatch: pytest.MonkeyPatch, moment: datetime) -> None:
    monkeypatch.setattr(timezone, "now", lambda: moment)


def _set(player: Player, value: object) -> PlayerPrivacy:
    return update_privacy(
        player=player, actor=player.account, changes={"public_card": value}
    )


def _stored(player: Player) -> bool:
    return PlayerPrivacy.objects.values_list("public_card", flat=True).get(
        player=player
    )


def _force_on(player: Player) -> Player:
    """Turn the stored setting on past the age check (a test shortcut)."""
    PlayerPrivacy.objects.filter(player=player).update(public_card=True)
    return Player.objects.select_related("account", "privacy").get(pk=player.pk)


def _patch(client: Client, privacy: dict[str, object]) -> Any:
    return client.patch(
        ME_PLAYER, json.dumps({"privacy": privacy}), content_type="application/json"
    )


def _client(player: Player) -> Client:
    client = Client()
    client.force_login(player.account)
    return client


# Off by default


@pytest.mark.parametrize("minor", [False, True])
def test_a_new_player_starts_with_the_card_off(*, minor: bool) -> None:
    player = PlayerFactory.create(minor=minor)

    assert _stored(player) is False


def test_the_column_is_off_for_a_row_that_does_not_name_it() -> None:
    # The release before this one inserts rows without the column.
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT column_default, is_nullable FROM information_schema.columns "
            "WHERE table_name = 'players_playerprivacy' "
            "AND column_name = 'public_card'"
        )
        assert cursor.fetchone() == ("false", "NO")


def test_it_is_not_a_signed_in_visibility_level() -> None:
    player = PlayerFactory.create()

    assert "public_card" in PlayerPrivacy.FIELDS
    assert "public_card" not in PlayerPrivacy.SETTINGS
    with pytest.raises(ValueError, match="not a privacy setting"):
        player.privacy.visible_to("public_card", player.account)


# Turning it on and off


def test_an_adult_turns_it_on_and_off_with_one_event_each() -> None:
    player = PlayerFactory.create()

    assert _set(player, True).public_card is True
    assert _stored(player) is True
    _set(player, True)
    _set(player, False)

    assert _stored(player) is False
    events = AuditEvent.objects.order_by("pk")
    assert [(event.action, event.before, event.after) for event in events] == [
        (
            AuditAction.PRIVACY_CHANGE,
            {"public_card": False},
            {"public_card": True},
        ),
        (
            AuditAction.PRIVACY_CHANGE,
            {"public_card": True},
            {"public_card": False},
        ),
    ]


# The model turns 1 and "True" into True, so those are refused too.
@pytest.mark.parametrize("value", [True, 1, "True", "1"])
def test_a_minor_cannot_turn_it_on(value: object) -> None:
    player = PlayerFactory.create(minor=True)

    with pytest.raises(ValidationError) as caught:
        _set(player, value)

    assert caught.value.message_dict == {"public_card": [PUBLIC_CARD_FROM_18_MESSAGE]}
    assert caught.value.error_dict["public_card"][0].code == "invalid"
    assert _stored(player) is False
    assert not AuditEvent.objects.exists()


@pytest.mark.parametrize("missing", ["birth_year", "birth_month"])
def test_a_player_with_no_birth_year_or_month_cannot_turn_it_on(missing: str) -> None:
    player = PlayerFactory.create()
    Player.objects.filter(pk=player.pk).update(**{missing: None})

    with pytest.raises(ValidationError) as caught:
        _set(player, True)

    assert caught.value.message_dict == {"public_card": [PUBLIC_CARD_FROM_18_MESSAGE]}


def test_a_refused_card_changes_no_other_setting() -> None:
    player = PlayerFactory.create(minor=True)
    before = PlayerPrivacy.objects.values().get(player=player)

    with pytest.raises(ValidationError):
        update_privacy(
            player=player,
            actor=player.account,
            changes={"stats_visibility": "signed_in", "public_card": True},
        )

    assert PlayerPrivacy.objects.values().get(player=player) == before


def test_turning_it_off_always_works() -> None:
    player = _force_on(PlayerFactory.create(minor=True))
    Player.objects.filter(pk=player.pk).update(birth_year=None, birth_month=None)

    _set(player, False)

    assert _stored(player) is False


def test_it_opens_at_18_and_nothing_turns_it_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Born January 2009: 18 from 31 January 2027 at UTC-12.
    _at(monkeypatch, datetime(2026, 6, 15, 12, tzinfo=UTC))
    player = create_player(
        account=UserFactory.create(),
        first_name="Quenby",
        last_name="Marlowfield",
        birth_year=2009,
        birth_month=1,
        gender_division="womens",
    )
    _at(monkeypatch, datetime(2027, 1, 31, 11, 59, tzinfo=UTC))
    with pytest.raises(ValidationError):
        _set(player, True)

    _at(monkeypatch, datetime(2027, 1, 31, 12, tzinfo=UTC))
    assert _stored(player) is False
    _set(player, True)

    assert _stored(player) is True


def test_a_value_that_is_not_true_or_false_is_refused_without_echoing_it() -> None:
    player = PlayerFactory.create()

    with pytest.raises(ValidationError) as caught:
        _set(player, "made-up-value")

    assert list(caught.value.message_dict) == ["public_card"]
    assert "made-up-value" not in str(caught.value)
    assert _stored(player) is False


# The API


def test_the_player_reads_and_changes_it_through_the_api() -> None:
    player = PlayerFactory.create()
    client = _client(player)
    assert client.get(ME_PLAYER).json()["privacy"]["public_card"] is False

    turned_on = _patch(client, {"public_card": True})

    assert turned_on.status_code == 200
    assert turned_on.json()["privacy"]["public_card"] is True
    assert _stored(player) is True


def test_a_minor_gets_a_fixed_422_on_the_setting() -> None:
    response = _patch(_client(PlayerFactory.create(minor=True)), {"public_card": True})

    assert response.status_code == 422
    assert response.json()["errors"] == [
        {
            "field": "body.privacy.public_card",
            "code": "invalid",
            "message": (
                "You can show your rating card on other websites only from age 18."
            ),
        }
    ]


@pytest.mark.parametrize("value", ["true", 1, "made-up-value", None])
def test_only_a_json_boolean_is_taken(value: object) -> None:
    player = PlayerFactory.create()

    response = _patch(_client(player), {"public_card": value})

    assert response.status_code == 422
    [error] = response.json()["errors"]
    assert error["field"] == "body.privacy.public_card"
    assert "made-up-value" not in response.content.decode()
    assert _stored(player) is False


def test_null_is_refused_with_a_fixed_message() -> None:
    # Null clears no other privacy setting either: each is a 422.
    client = _client(PlayerFactory.create())

    assert _patch(client, {"stats_visibility": None}).status_code == 422
    response = _patch(client, {"public_card": None})

    assert response.json()["errors"] == [
        {
            "field": "body.privacy.public_card",
            "code": "invalid",
            "message": "Choose on or off.",
        }
    ]


# Who the card shows


def test_the_card_shows_an_adult_who_turned_it_on() -> None:
    assert public_card_shown(_force_on(PlayerFactory.create())) is True


def test_the_card_hides_a_player_who_did_not_turn_it_on() -> None:
    player = PlayerFactory.create()

    assert public_card_shown(player) is False


def test_the_card_hides_a_minor_whatever_is_stored() -> None:
    assert public_card_shown(_force_on(PlayerFactory.create(minor=True))) is False


def test_the_card_hides_an_inactive_account() -> None:
    player = _force_on(PlayerFactory.create())
    player.account.is_active = False

    assert public_card_shown(player) is False


@pytest.mark.parametrize(
    ("year", "month"),
    [
        (None, 6),
        (1990, None),
        (None, None),
        (1990, 0),
        (1990, 13),
        ("1990", 6),
        (True, True),
    ],
)
def test_an_unknown_age_is_never_an_adult(year: Any, month: Any) -> None:
    player = _force_on(PlayerFactory.create())
    player.birth_year, player.birth_month = year, month

    assert is_known_adult(player) is False
    assert public_card_shown(player) is False


# Removal


def test_account_deletion_turns_it_off() -> None:
    # The under-13 removal runs the same deletion (ADR 0059).
    player = _force_on(PlayerFactory.create())
    # A match keeps the Player, cleared, instead of deleting it.
    others = [PlayerFactory.create() for _ in range(3)]
    saved_match(players={Team.A: [player, others[0]], Team.B: others[1:]})

    delete_account(player.account, actor=player.account)

    assert _stored(player) is False
