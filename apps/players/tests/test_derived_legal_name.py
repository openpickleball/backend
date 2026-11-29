"""The legal name is derived from the first and last name (issue #389, ADR 0070).

A Player stores no legal name. ``Player.legal_name`` is "First Last" from
the stored names, or empty when either is NULL. The signup hold keeps the
first and last name, and a hold in the old shape (the legal name and the
first name) is refused. Made-up names only.
"""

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


def test_no_legal_name_column() -> None:
    assert "legal_name" not in {f.name for f in Player._meta.concrete_fields}


@pytest.mark.django_db
def test_the_legal_name_is_first_and_last() -> None:
    player = PlayerFactory.create(first_name="Wren", last_name="Tallowmere")

    assert Player.objects.get(pk=player.pk).legal_name == "Wren Tallowmere"


@pytest.mark.django_db
def test_the_legal_name_is_empty_without_the_names() -> None:
    assert _null_names(PlayerFactory.create()).legal_name == ""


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
def test_account_deletion_leaves_no_legal_name() -> None:
    # In a Match, so the Player is kept, cleared (ADR 0048).
    player = PlayerFactory.create()
    others = PlayerFactory.create_batch(3)
    saved_match(players={Team.A: [player, others[0]], Team.B: others[1:]})

    delete_account(player.account, actor=player.account)

    kept = Player.objects.get(pk=player.pk)
    assert (kept.first_name, kept.last_name) == (None, None)
    assert kept.legal_name == ""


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
def test_the_own_profile_shows_an_empty_legal_name_without_the_names(
    client: Client,
) -> None:
    player = _null_names(PlayerFactory.create())
    client.force_login(player.account)

    response = client.get(ME_PLAYER)

    assert response.status_code == 200
    body = response.json()
    assert (body["legal_name"], body["first_name"], body["last_name"]) == ("", "", "")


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
        "fields": ["birth_month", "birth_year", "gender_division", "legal_name"]
    }
    values: list[tuple[str, object]] = response.context["values"]
    return values


@pytest.mark.django_db
def test_the_reveal_shows_the_derived_legal_name(client: Client) -> None:
    player = PlayerFactory.create(first_name="Wren", last_name="Tallowmere")

    assert ("Legal name", "Wren Tallowmere") in _reveal(client, player)


@pytest.mark.django_db
def test_the_reveal_shows_an_empty_legal_name_without_the_names(
    client: Client,
) -> None:
    player = _null_names(PlayerFactory.create())

    assert ("Legal name", "") in _reveal(client, player)
