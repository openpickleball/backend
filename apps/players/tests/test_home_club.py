"""A Player's home club (issue #157).

Only the player sets or changes it, through ``create_player`` and
``update_profile``; others only remove it (Account deletion, the under-13
removal, a Club delete). ``club_visibility`` decides who else sees
it. A home club is one of the player's Clubs (#884, ``test_memberships``),
so choosing one changes both. Made-up data only.
"""

import json
from collections.abc import Iterator
from typing import Any

import pytest
from allauth.account.models import EmailAddress
from django.contrib.contenttypes.models import ContentType
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.test import Client

from apps.accounts.deletion import delete_account
from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs.models import Club
from apps.clubs.tests.factories import ClubFactory
from apps.exports.builder import build_export
from apps.matches.models import Team
from apps.players.age import age_limit_date
from apps.players.models import Player, Visibility
from apps.players.services import (
    RANKINGS_FROM_18_MESSAGE,
    UNKNOWN_CLUB_MESSAGE,
    NotOwnPlayer,
    create_player,
    update_privacy,
    update_profile,
)
from apps.players.tests.factories import PlayerFactory
from apps.public_ids.codes import CodeType, generate
from apps.ratings.tests.builders import saved_match

pytestmark = pytest.mark.django_db

ME_PLAYER = "/api/v1/me/player"
NEW_PLAYER = {
    "first_name": "Robin",
    "last_name": "Quill",
    "birth_year": 1985,
    "birth_month": 3,
    "gender_division": "womens",
}


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def club() -> Club:
    return ClubFactory.create(name="Madeup Paddle Club")


def signed_in(account: Any) -> Client:
    client = Client()
    client.force_login(account)
    return client


def verified_account() -> Any:
    account = UserFactory.create()
    EmailAddress.objects.create(
        user=account, email=account.email, verified=True, primary=True
    )
    return account


def patch(client: Client, data: Any) -> Any:
    return client.patch(ME_PLAYER, json.dumps(data), content_type="application/json")


def post(client: Client, data: Any) -> Any:
    return client.post(ME_PLAYER, json.dumps(data), content_type="application/json")


def profile(client: Client, player: Player) -> Any:
    return client.get(f"/api/v1/players/{player.public_code}")


def club_out(club: Club) -> dict[str, str]:
    return {"code": club.public_code, "name": club.name}


def stored_club(player: Player) -> Club | None:
    return Player.objects.select_related("home_club").get(pk=player.pk).home_club


def profile_events(player: Player) -> list[AuditEvent]:
    return list(
        AuditEvent.objects.filter(
            action=AuditAction.PLAYER_PROFILE_CHANGE,
            target_content_type=ContentType.objects.get_for_model(Player),
            target_object_id=str(player.pk),
        )
    )


# The services


def test_a_new_player_has_no_home_club() -> None:
    assert PlayerFactory.create().home_club is None


def test_create_player_takes_a_home_club(club: Club) -> None:
    player = create_player(
        account=UserFactory.create(),
        first_name="Robin",
        last_name="Quill",
        birth_year=1985,
        birth_month=3,
        gender_division="womens",
        home_club=club,
    )

    assert stored_club(player) == club


def test_create_player_refuses_a_club_that_is_gone(club: Club) -> None:
    Club.objects.filter(pk=club.pk).delete()

    with pytest.raises(ValidationError) as caught:
        create_player(
            account=UserFactory.create(),
            first_name="Robin",
            last_name="Quill",
            birth_year=1985,
            birth_month=3,
            gender_division="womens",
            home_club=club,
        )

    assert caught.value.message_dict == {"home_club": [UNKNOWN_CLUB_MESSAGE]}
    assert not Player.objects.exists()


def test_the_player_sets_their_home_club_with_a_name_only_event(club: Club) -> None:
    player = PlayerFactory.create()

    update_profile(player=player, actor=player.account, changes={"home_club": club})

    assert stored_club(player) == club
    [event] = profile_events(player)
    assert event.actor_user_id == player.account_id
    assert event.after == {"changed_fields": ["clubs", "home_club"]}
    stored = json.dumps([event.before, event.after, event.reason])
    assert club.public_code not in stored
    assert club.name not in stored
    assert str(club.pk) not in json.dumps(event.after)


def test_the_player_changes_and_removes_their_home_club(club: Club) -> None:
    other = ClubFactory.create()
    player = PlayerFactory.create()
    update_profile(player=player, actor=player.account, changes={"home_club": club})

    update_profile(player=player, actor=player.account, changes={"home_club": other})
    assert stored_club(player) == other
    update_profile(player=player, actor=player.account, changes={"home_club": None})

    assert stored_club(player) is None
    assert len(profile_events(player)) == 3


def test_the_same_home_club_again_records_nothing(club: Club) -> None:
    player = PlayerFactory.create()
    update_profile(player=player, actor=player.account, changes={"home_club": club})

    update_profile(player=player, actor=player.account, changes={"home_club": club})

    assert len(profile_events(player)) == 1


def test_nobody_else_sets_a_home_club(club: Club) -> None:
    player = PlayerFactory.create()
    intruder = UserFactory.create()

    with pytest.raises(NotOwnPlayer):
        update_profile(player=player, actor=intruder, changes={"home_club": club})

    assert stored_club(player) is None
    assert profile_events(player) == []


@pytest.mark.parametrize("value", [1, "C-123", object()])
def test_a_home_club_that_is_not_a_club_is_refused(value: object) -> None:
    player = PlayerFactory.create()

    with pytest.raises(ValidationError) as caught:
        update_profile(
            player=player, actor=player.account, changes={"home_club": value}
        )

    assert caught.value.message_dict == {"home_club": [UNKNOWN_CLUB_MESSAGE]}


def test_a_home_club_deleted_meanwhile_is_refused(club: Club) -> None:
    player = PlayerFactory.create()
    Club.objects.filter(pk=club.pk).delete()

    with pytest.raises(ValidationError) as caught:
        update_profile(player=player, actor=player.account, changes={"home_club": club})

    assert caught.value.message_dict == {"home_club": [UNKNOWN_CLUB_MESSAGE]}
    assert profile_events(player) == []


def test_deleting_the_club_removes_the_home_club(club: Club) -> None:
    player = PlayerFactory.create()
    update_profile(player=player, actor=player.account, changes={"home_club": club})

    club.delete()

    assert stored_club(player) is None
    assert Player.objects.filter(pk=player.pk).exists()


def test_account_deletion_clears_a_kept_players_home_club(club: Club) -> None:
    player = PlayerFactory.create()
    others = [PlayerFactory.create() for _ in range(3)]
    saved_match(players={Team.A: [player, others[0]], Team.B: others[1:]})
    update_profile(player=player, actor=player.account, changes={"home_club": club})

    result = delete_account(player.account, actor=player.account)

    assert result.player_kept
    assert stored_club(player) is None
    assert Club.objects.filter(pk=club.pk).exists()


def test_the_data_export_has_the_home_club(club: Club) -> None:
    player = PlayerFactory.create()
    update_profile(player=player, actor=player.account, changes={"home_club": club})

    export = build_export(player.account)

    assert export.profile is not None
    assert export.profile.home_club is not None
    assert export.profile.home_club.model_dump() == club_out(club)


# The own profile at /api/v1/me/player


def test_patch_sets_the_home_club_by_code(club: Club) -> None:
    player = PlayerFactory.create()
    client = signed_in(player.account)

    response = patch(client, {"home_club": club.public_code.lower()})

    assert response.status_code == 200, response.json()
    assert response.json()["home_club"] == club_out(club)
    assert client.get(ME_PLAYER).json()["home_club"] == club_out(club)
    assert [event.after for event in profile_events(player)] == [
        {"changed_fields": ["clubs", "home_club"]}
    ]


def test_patch_null_removes_the_home_club(club: Club) -> None:
    player = PlayerFactory.create()
    update_profile(player=player, actor=player.account, changes={"home_club": club})

    response = patch(signed_in(player.account), {"home_club": None})

    assert response.status_code == 200
    assert response.json()["home_club"] is None
    assert stored_club(player) is None


@pytest.mark.parametrize("code", ["unknown", "malformed", "nul"])
def test_patch_refuses_an_unknown_or_malformed_code_with_fixed_text(
    club: Club, code: str
) -> None:
    sent = {
        "unknown": generate(CodeType.CLUB),
        "malformed": "C-NOTACODE",
        "nul": "C-\x00",
    }[code]
    player = PlayerFactory.create()

    response = patch(signed_in(player.account), {"home_club": sent, "city": "Elm"})

    assert response.status_code == 422
    body = response.json()
    assert body["errors"] == [
        {"field": "body.home_club", "code": "invalid", "message": UNKNOWN_CLUB_MESSAGE}
    ]
    assert sent not in response.content.decode()
    assert Player.objects.get(pk=player.pk).city != "Elm"
    assert profile_events(player) == []


def test_a_refused_privacy_change_keeps_the_home_club(club: Club) -> None:
    # The service refuses a player aged 13 to 17 widening ranking_visibility,
    # after the home club was read from the same body.
    player = PlayerFactory.create(minor=True)

    response = patch(
        signed_in(player.account),
        {
            "home_club": club.public_code,
            "privacy": {"ranking_visibility": "signed_in"},
        },
    )

    assert response.status_code == 422
    assert [
        (error["field"], error["message"]) for error in response.json()["errors"]
    ] == [("body.privacy.ranking_visibility", RANKINGS_FROM_18_MESSAGE)]
    assert stored_club(player) is None


def test_create_takes_a_home_club_from_the_body(club: Club) -> None:
    client = signed_in(verified_account())

    response = post(client, {**NEW_PLAYER, "home_club": club.public_code})

    assert response.status_code == 201, response.json()
    assert response.json()["home_club"] == club_out(club)


def test_create_without_a_home_club_has_none() -> None:
    response = post(signed_in(verified_account()), NEW_PLAYER)

    assert response.status_code == 201
    assert response.json()["home_club"] is None


def test_create_refuses_an_unknown_home_club() -> None:
    sent = generate(CodeType.CLUB)

    response = post(signed_in(verified_account()), {**NEW_PLAYER, "home_club": sent})

    assert response.status_code == 422
    assert response.json()["errors"] == [
        {"field": "body.home_club", "code": "invalid", "message": UNKNOWN_CLUB_MESSAGE}
    ]
    assert sent not in response.content.decode()
    assert not Player.objects.exists()


def test_an_under_13_age_wins_over_an_unknown_home_club() -> None:
    body = {
        **NEW_PLAYER,
        "birth_year": age_limit_date().year - 5,
        "birth_month": 1,
        "home_club": generate(CodeType.CLUB),
    }

    response = post(signed_in(verified_account()), body)

    assert response.status_code == 422
    [error] = response.json()["errors"]
    assert error["field"] == "body.birth_month"
    assert not Player.objects.exists()


# Another Account's view at /api/v1/players/{code}


def test_another_account_sees_a_shown_home_club(club: Club) -> None:
    player = PlayerFactory.create()
    update_profile(player=player, actor=player.account, changes={"home_club": club})

    body = profile(signed_in(UserFactory.create()), player).json()

    assert body["home_club"] == club_out(club)


def test_a_private_home_club_is_null_for_another_account(club: Club) -> None:
    player = PlayerFactory.create()
    update_profile(player=player, actor=player.account, changes={"home_club": club})
    update_privacy(
        player=player,
        actor=player.account,
        changes={"club_visibility": Visibility.PRIVATE},
    )

    response = profile(signed_in(UserFactory.create()), player)

    assert response.status_code == 200
    assert response.json()["home_club"] is None
    assert club.public_code not in response.content.decode()
    assert club.name not in response.content.decode()
    # The player still sees their own.
    own = profile(signed_in(player.account), player).json()
    assert own["home_club"] == club_out(club)


def test_a_minor_home_club_starts_hidden(club: Club) -> None:
    player = PlayerFactory.create(minor=True)
    update_profile(player=player, actor=player.account, changes={"home_club": club})

    body = profile(signed_in(UserFactory.create()), player).json()

    assert body["home_club"] is None


def test_an_inactive_players_profile_is_a_404(club: Club) -> None:
    player = PlayerFactory.create()
    update_profile(player=player, actor=player.account, changes={"home_club": club})
    type(player.account).objects.filter(pk=player.account_id).update(is_active=False)

    response = profile(signed_in(UserFactory.create()), player)

    assert response.status_code == 404
    assert club.public_code not in response.content.decode()
