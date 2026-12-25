"""A Player has no legal name, only a first and last name (#389, #507).

ADR 0070 dropped the stored legal name; ADR 0119 dropped the derived one
too. No property, response field, export field, or admin value joins the
two names. Sending ``legal_name`` to the Player create or PATCH endpoint
gets a 422, as an unknown key. The admin reveal shows the first and last
name, and its Audit Event names them. The signup hold keeps the first and
last name, and a hold in the old shape (the legal name and the first
name) is refused. Made-up names only.
"""

import json

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.contrib.sessions.backends.db import SessionStore
from django.test import Client
from django.urls import reverse

from apps.accounts.deletion import delete_account
from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.audit.services import record_event
from apps.matches.models import Team
from apps.players.models import Player
from apps.players.services import update_profile
from apps.players.signup import (
    SIGNUP_DETAILS_SESSION_KEY,
    SignupDetails,
    hold_signup_details,
    peek_signup_details,
)
from apps.players.tests.factories import PlayerFactory
from apps.ratings.tests.builders import saved_match

ME_PLAYER = "/api/v1/me/player"


def _null_names(player: Player) -> Player:
    # A Player stored before the names, or after a removal (ADR 0062).
    Player.objects.filter(pk=player.pk).update(first_name=None, last_name=None)
    return Player.objects.get(pk=player.pk)


def test_no_legal_name_column_or_property() -> None:
    assert "legal_name" not in {f.name for f in Player._meta.get_fields()}
    assert not hasattr(Player, "legal_name")


@pytest.mark.django_db
def test_update_profile_refuses_the_legal_name_before_any_write() -> None:
    player = PlayerFactory.create(first_name="Wren", last_name="Tallowmere")

    with pytest.raises(ValueError, match="Not a field that can be changed"):
        update_profile(
            player=player, actor=player.account, changes={"legal_name": "Other Name"}
        )

    stored = Player.objects.get(pk=player.pk)
    assert (stored.first_name, stored.last_name) == ("Wren", "Tallowmere")
    assert not AuditEvent.objects.filter(
        action=AuditAction.PLAYER_PROFILE_CHANGE
    ).exists()


@pytest.mark.django_db
def test_account_deletion_clears_the_names() -> None:
    # In a Match, so the Player is kept, cleared (ADR 0048).
    player = PlayerFactory.create()
    others = PlayerFactory.create_batch(3)
    saved_match(players={Team.A: [player, others[0]], Team.B: others[1:]})

    delete_account(player.account, actor=player.account)

    kept = Player.objects.get(pk=player.pk)
    assert (kept.first_name, kept.last_name) == (None, None)


def _account(pk: int) -> User:
    account: User = get_user_model()(pk=pk)
    return account


def test_the_hold_keeps_the_first_and_last_name() -> None:
    details = SignupDetails(
        birth_year=2000,
        birth_month=4,
        gender_division="mens",
        first_name="Sam",
        last_name="Van Quill",
        city="",
        region="",
    )
    session = SessionStore()
    hold_signup_details(session, _account(7), details)

    held = session[SIGNUP_DETAILS_SESSION_KEY]
    assert (held["first_name"], held["last_name"]) == ("Sam", "Van Quill")
    assert "legal_name" not in held
    assert peek_signup_details(session, _account(7)) == details


def test_an_old_shape_hold_is_refused() -> None:
    session = SessionStore()
    session[SIGNUP_DETAILS_SESSION_KEY] = {
        "account": 7,
        "year": 2000,
        "month": 4,
        "gender_division": "mens",
        "legal_name": "Sam Quill",
        "city": "",
        "region": "",
        "first_name": "Sam",
    }

    assert peek_signup_details(session, _account(7)) is None


@pytest.mark.parametrize("last_name", [None, "", 5])
def test_a_hold_without_a_last_name_is_refused(last_name: object) -> None:
    session = SessionStore()
    session[SIGNUP_DETAILS_SESSION_KEY] = {
        "account": 7,
        "year": 2000,
        "month": 4,
        "gender_division": "mens",
        "city": "",
        "region": "",
        "first_name": "Sam",
        "last_name": last_name,
    }

    assert peek_signup_details(session, _account(7)) is None


@pytest.mark.django_db
def test_the_own_profile_has_no_legal_name(client: Client) -> None:
    player = PlayerFactory.create(first_name="Wren", last_name="Tallowmere")
    client.force_login(player.account)

    response = client.get(ME_PLAYER)

    assert response.status_code == 200
    body = response.json()
    assert "legal_name" not in body
    assert (body["first_name"], body["last_name"]) == ("Wren", "Tallowmere")


@pytest.mark.django_db
def test_the_own_profile_shows_empty_names_without_them(client: Client) -> None:
    player = _null_names(PlayerFactory.create())
    client.force_login(player.account)

    response = client.get(ME_PLAYER)

    assert response.status_code == 200
    body = response.json()
    assert "legal_name" not in body
    assert (body["first_name"], body["last_name"]) == ("", "")


@pytest.mark.django_db
def test_patch_refuses_a_legal_name_as_an_unknown_key(client: Client) -> None:
    player = PlayerFactory.create(first_name="Wren", last_name="Tallowmere")
    client.force_login(player.account)

    response = client.patch(
        ME_PLAYER,
        json.dumps({"legal_name": "Other Madeup", "city": "Madeupton"}),
        content_type="application/json",
    )

    assert response.status_code == 422
    [error] = response.json()["errors"]
    assert (error["field"], error["code"]) == ("body.legal_name", "extra_forbidden")
    assert "Other Madeup" not in response.content.decode()
    stored = Player.objects.get(pk=player.pk)
    assert (stored.first_name, stored.last_name) == ("Wren", "Tallowmere")
    assert stored.city != "Madeupton"
    assert not AuditEvent.objects.filter(
        action=AuditAction.PLAYER_PROFILE_CHANGE
    ).exists()


def _revealer() -> User:
    account: User = UserFactory.create(is_staff=True)
    account.user_permissions.add(
        *Permission.objects.filter(
            content_type__app_label="players",
            codename__in=("view_player", "view_personal_data"),
        )
    )
    return account


def _reveal(client: Client, player: Player) -> list[tuple[str, object]]:
    client.force_login(_revealer())
    response = client.post(
        reverse("admin:players_player_personal_data", args=[player.pk])
    )
    assert response.status_code == 200
    [event] = AuditEvent.objects.filter(action=AuditAction.PLAYER_PERSONAL_DATA_VIEW)
    assert event.after == {
        "fields": [
            "birth_month",
            "birth_year",
            "first_name",
            "gender_division",
            "last_name",
        ]
    }
    values: list[tuple[str, object]] = response.context["values"]
    return values


@pytest.mark.django_db
def test_the_reveal_shows_the_first_and_last_name(client: Client) -> None:
    player = PlayerFactory.create(first_name="Wren", last_name="Tallowmere")

    values = _reveal(client, player)

    assert ("First name", "Wren") in values
    assert ("Last name", "Tallowmere") in values
    assert "Legal name" not in dict(values)


@pytest.mark.django_db
def test_the_reveal_shows_no_names_without_them(client: Client) -> None:
    player = _null_names(PlayerFactory.create())

    values = _reveal(client, player)

    assert ("First name", None) in values
    assert ("Last name", None) in values


@pytest.mark.django_db
def test_an_old_reveal_event_keeps_its_fields(client: Client) -> None:
    """The audit log is append-only: an event naming ``legal_name`` stays."""
    player = PlayerFactory.create()
    old = record_event(
        action=AuditAction.PLAYER_PERSONAL_DATA_VIEW,
        actor=_revealer(),
        target=player,
        after={
            "fields": ["birth_month", "birth_year", "gender_division", "legal_name"]
        },
    )

    client.force_login(_revealer())
    response = client.post(
        reverse("admin:players_player_personal_data", args=[player.pk])
    )

    assert response.status_code == 200
    assert (
        AuditEvent.objects.filter(action=AuditAction.PLAYER_PERSONAL_DATA_VIEW).count()
        == 2
    )
    old.refresh_from_db()
    assert old.after == {
        "fields": ["birth_month", "birth_year", "gender_division", "legal_name"]
    }
