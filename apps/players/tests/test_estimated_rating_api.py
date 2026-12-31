"""The player's own estimated rating in the API (issue #862).

``POST /api/v1/me/player`` takes it from the stored sign-up details, the
session's, or the body. PATCH only removes it. Only the player reads it, with
one exception: the maintainer's private evaluation export for scoring (ADR
0157). Made-up data only.
"""

import json
from datetime import datetime
from decimal import Decimal
from typing import Any

import pytest
from allauth.account.models import EmailAddress
from django.test import Client
from django.utils import timezone

from apps.accounts.deletion import delete_account
from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditEvent
from apps.exports.builder import build_export
from apps.matches.models import Team
from apps.players.estimate import (
    DECIMALS_MESSAGE,
    NUMBER_MESSAGE,
    REMOVE_ONLY_MESSAGE,
)
from apps.players.models import Player, SignupHold
from apps.players.services import update_profile
from apps.players.signup import (
    SignupDetails,
    hold_signup_details,
    store_signup_hold,
)
from apps.players.tests.factories import PlayerFactory
from apps.players.tests.test_underage_removal import _moderator
from apps.players.underage import remove_underage_player
from apps.ratings.tests.builders import saved_match

pytestmark = pytest.mark.django_db

ME_PLAYER = "/api/v1/me/player"
ESTIMATE = Decimal("3.25")
GIVEN_AT = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.get_default_timezone())
BODY = {
    "first_name": "Bodyname",
    "last_name": "Bodysurname",
    "birth_year": 1980,
    "birth_month": 2,
    "gender_division": "mens",
}
DETAILS = SignupDetails(
    birth_year=1985,
    birth_month=3,
    gender_division="womens",
    first_name="Heldname",
    last_name="Heldsurname",
    city="",
    region="",
    estimated_rating=ESTIMATE,
    estimated_rating_given_at=GIVEN_AT,
)


def _signed_in() -> tuple[Client, Any]:
    account = UserFactory.create()
    EmailAddress.objects.create(
        user=account, email=account.email, verified=True, primary=True
    )
    client = Client()
    client.force_login(account)
    return client, account


def _post(client: Client, data: dict[str, Any]) -> Any:
    return client.post(ME_PLAYER, json.dumps(data), content_type="application/json")


# Creating the Player


@pytest.mark.parametrize("value", [3.25, "3.25"])
def test_the_body_gives_the_estimate_and_the_time_of_the_create(value: object) -> None:
    client, _ = _signed_in()
    before = timezone.now()

    response = _post(client, {**BODY, "estimated_rating": value})

    assert response.status_code == 201, response.json()
    assert response.json()["estimated_rating"] == "3.25"
    player = Player.objects.get()
    assert player.estimated_rating == ESTIMATE
    assert player.estimated_rating_given_at is not None
    assert before <= player.estimated_rating_given_at <= timezone.now()


@pytest.mark.parametrize("value", [None, "", " "])
def test_the_body_may_give_no_estimate(value: object) -> None:
    client, _ = _signed_in()

    response = _post(client, {**BODY, "estimated_rating": value})

    assert response.status_code == 201, response.json()
    assert response.json()["estimated_rating"] is None
    assert response.json()["estimated_rating_given_at"] is None


@pytest.mark.parametrize("body", [{}, {"estimated_rating": None}])
def test_an_empty_body_takes_the_stored_estimate(body: dict[str, Any]) -> None:
    client, account = _signed_in()
    hold = store_signup_hold(account, DETAILS)

    response = _post(client, body)

    assert response.status_code == 201, response.json()
    player = Player.objects.get()
    assert player.first_name == "Heldname"
    assert player.estimated_rating == ESTIMATE
    assert player.estimated_rating_given_at == hold.created_at


@pytest.mark.parametrize(
    ("extra", "expected"),
    [({}, None), ({"estimated_rating": 4}, Decimal("4.00"))],
)
def test_a_body_replaces_the_stored_estimate(
    extra: dict[str, Any], expected: Decimal | None
) -> None:
    client, account = _signed_in()
    store_signup_hold(account, DETAILS)

    response = _post(client, {**BODY, **extra})

    assert response.status_code == 201, response.json()
    player = Player.objects.get()
    assert player.first_name == "Bodyname"
    assert player.estimated_rating == expected
    assert not SignupHold.objects.exists()


def test_an_estimate_alone_replaces_the_stored_details_like_any_field() -> None:
    client, account = _signed_in()
    store_signup_hold(account, DETAILS)

    response = _post(client, {"estimated_rating": 4})

    # The rest of the details are then required from the body.
    assert response.status_code == 422
    assert not Player.objects.exists()
    assert SignupHold.objects.get().estimated_rating == ESTIMATE


def test_the_session_hold_gives_the_estimate_and_its_time() -> None:
    client, account = _signed_in()
    session = client.session
    hold_signup_details(session, account, DETAILS)
    session.save()

    response = _post(client, {})

    assert response.status_code == 201, response.json()
    player = Player.objects.get()
    assert player.estimated_rating == ESTIMATE
    assert player.estimated_rating_given_at == GIVEN_AT


@pytest.mark.parametrize("stored", [None, ESTIMATE])
def test_an_existing_player_keeps_what_it_has(stored: Decimal | None) -> None:
    client, account = _signed_in()
    PlayerFactory.create(account=account, estimated_rating=stored)

    response = _post(client, {"estimated_rating": 5})

    assert response.status_code == 200
    assert Player.objects.get().estimated_rating == stored


@pytest.mark.parametrize(
    ("value", "code", "message"),
    [
        (9, "max_value", NUMBER_MESSAGE),
        (1.99, "min_value", NUMBER_MESSAGE),
        ("abc", "invalid", NUMBER_MESSAGE),
        (True, "invalid", NUMBER_MESSAGE),
        ([3], "invalid", NUMBER_MESSAGE),
        ({}, "invalid", NUMBER_MESSAGE),
        (3.333, "max_decimal_places", DECIMALS_MESSAGE),
    ],
)
def test_a_bad_estimate_is_a_fixed_422(value: object, code: str, message: str) -> None:
    client, _ = _signed_in()

    response = _post(client, {**BODY, "estimated_rating": value})

    assert response.status_code == 422
    assert response.json()["errors"] == [
        {"field": "body.estimated_rating", "code": code, "message": message}
    ]
    assert not Player.objects.exists()


# Removing it with PATCH


def _patch(client: Client, data: dict[str, Any]) -> Any:
    return client.patch(ME_PLAYER, json.dumps(data), content_type="application/json")


def _player_with_estimate() -> tuple[Client, Any]:
    client, account = _signed_in()
    PlayerFactory.create(account=account, estimated_rating=ESTIMATE, city="Lakeview")
    return client, account


def test_patch_null_removes_the_estimate_from_every_read() -> None:
    client, account = _player_with_estimate()

    response = _patch(client, {"estimated_rating": None})

    assert response.status_code == 200, response.json()
    for body in (
        response.json(),
        client.get(ME_PLAYER).json(),
        _post(client, {}).json(),
        json.loads(build_export(account).model_dump_json())["profile"],
    ):
        assert body["estimated_rating"] is None
        assert body["estimated_rating_given_at"] is None
        assert body["city"] == "Lakeview"
    assert client.get("/api/v1/me/signup-details").status_code == 404
    event = AuditEvent.objects.get()
    assert event.after == {"changed_fields": ["estimated_rating"]}


def test_a_second_removal_changes_and_records_nothing() -> None:
    client, _ = _player_with_estimate()
    _patch(client, {"estimated_rating": None})

    response = _patch(client, {"estimated_rating": None})

    assert response.status_code == 200
    assert response.json()["estimated_rating"] is None
    assert AuditEvent.objects.count() == 1


def test_a_removal_goes_with_other_changes_in_one_event() -> None:
    client, _ = _player_with_estimate()

    response = _patch(client, {"estimated_rating": None, "city": "Hillcrest"})

    assert response.status_code == 200
    assert Player.objects.get().city == "Hillcrest"
    event = AuditEvent.objects.get()
    assert event.after == {"changed_fields": ["city", "estimated_rating"]}


@pytest.mark.parametrize("stored", [None, ESTIMATE])
@pytest.mark.parametrize("value", [4, 3.25, "3.25", "", " ", "abc", 9, True, [], {}])
def test_patch_refuses_any_value_and_applies_nothing(
    stored: Decimal | None, value: object
) -> None:
    client, account = _signed_in()
    PlayerFactory.create(account=account, estimated_rating=stored, city="Lakeview")

    response = _patch(client, {"estimated_rating": value, "city": "Hillcrest"})

    assert response.status_code == 422
    # The same answer with and without a stored estimate.
    assert response.json()["errors"] == [
        {
            "field": "body.estimated_rating",
            "code": "set_once",
            "message": REMOVE_ONLY_MESSAGE,
        }
    ]
    player = Player.objects.get()
    assert player.estimated_rating == stored
    assert player.city == "Lakeview"
    assert not AuditEvent.objects.exists()


@pytest.mark.parametrize("value", [None, "2026-01-02T03:04:05Z"])
def test_patch_does_not_know_the_time(value: object) -> None:
    client, _ = _player_with_estimate()

    response = _patch(client, {"estimated_rating_given_at": value})

    assert response.status_code == 422
    assert [(e["field"], e["code"]) for e in response.json()["errors"]] == [
        ("body.estimated_rating_given_at", "extra_forbidden")
    ]
    assert Player.objects.get().estimated_rating == ESTIMATE


def test_a_removed_estimate_cannot_be_given_again() -> None:
    client, _ = _player_with_estimate()
    _patch(client, {"estimated_rating": None})

    assert _patch(client, {"estimated_rating": 4}).status_code == 422
    created = _post(client, {"estimated_rating": 4})

    assert created.status_code == 200
    assert created.json()["estimated_rating"] is None
    assert Player.objects.get().estimated_rating is None


def test_a_removal_needs_the_players_own_session_and_its_csrf_token() -> None:
    _, account = _player_with_estimate()
    strict = Client(enforce_csrf_checks=True)
    strict.force_login(account)
    other, _ = _signed_in()

    assert _patch(Client(), {"estimated_rating": None}).status_code == 401
    assert _patch(strict, {"estimated_rating": None}).status_code == 403
    # Another Account with no Player has nothing to change.
    assert _patch(other, {"estimated_rating": None}).status_code == 404

    assert Player.objects.get().estimated_rating == ESTIMATE


def test_waiting_details_are_not_changed_by_patch() -> None:
    client, account = _signed_in()
    store_signup_hold(account, DETAILS)

    assert _patch(client, {"estimated_rating": None}).status_code == 404

    assert SignupHold.objects.get().estimated_rating == ESTIMATE


def test_the_message_is_fixed() -> None:
    assert REMOVE_ONLY_MESSAGE == (
        "Your estimated rating can't be changed, only removed."
    )


# Reading it


def test_the_player_reads_their_own_estimate() -> None:
    client, account = _signed_in()
    PlayerFactory.create(
        account=account,
        estimated_rating=Decimal("3.5"),
        estimated_rating_given_at=GIVEN_AT,
    )

    body = client.get(ME_PLAYER).json()

    assert body["estimated_rating"] == "3.50"
    assert datetime.fromisoformat(body["estimated_rating_given_at"]) == GIVEN_AT


def test_the_waiting_details_show_the_estimate() -> None:
    client, account = _signed_in()
    store_signup_hold(account, DETAILS)

    body = client.get("/api/v1/me/signup-details").json()

    assert body["estimated_rating"] == "3.25"


@pytest.mark.parametrize(
    "path", ["/api/v1/players/{code}", "/api/v1/players/search?q=Quill"]
)
@pytest.mark.parametrize("own", [False, True])
def test_a_profile_and_search_never_show_it(path: str, own: bool) -> None:
    client, account = _signed_in()
    fields: dict[str, Any] = {"account": account} if own else {}
    player = PlayerFactory.create(
        first_name="Robin", last_name="Quill", estimated_rating=ESTIMATE, **fields
    )

    response = client.get(path.format(code=player.public_code))

    assert response.status_code == 200, response.json()
    text = response.content.decode()
    assert player.public_code in text
    assert "estimated" not in text
    assert "3.25" not in text


# The data export


def test_the_export_holds_the_stored_estimate_of_the_account_only() -> None:
    account = UserFactory.create()
    PlayerFactory.create(
        account=account, estimated_rating=ESTIMATE, estimated_rating_given_at=GIVEN_AT
    )

    profile = json.loads(build_export(account).model_dump_json())["profile"]

    assert profile["estimated_rating"] == "3.25"
    assert datetime.fromisoformat(profile["estimated_rating_given_at"]) == GIVEN_AT


@pytest.mark.parametrize("estimate", [None, ESTIMATE])
def test_the_export_holds_the_waiting_estimate(estimate: Decimal | None) -> None:
    account = UserFactory.create()
    hold = store_signup_hold(account, DETAILS)
    SignupHold.objects.filter(pk=hold.pk).update(estimated_rating=estimate)

    section = build_export(account).signup_hold

    assert section is not None
    assert section.estimated_rating == (None if estimate is None else "3.25")


# Removing it


def _kept_player() -> Player:
    """A player with an estimate whom the Ledger keeps after a deletion."""
    player = PlayerFactory.create(
        estimated_rating=ESTIMATE, estimated_rating_given_at=GIVEN_AT
    )
    others = [PlayerFactory.create() for _ in range(3)]
    saved_match(players={Team.A: [player, others[0]], Team.B: others[1:]})
    return player


def _assert_cleared(player: Player) -> None:
    kept = Player.objects.get(pk=player.pk)
    assert kept.estimated_rating is None
    assert kept.estimated_rating_given_at is None


def test_account_deletion_clears_a_kept_players_estimate() -> None:
    player = _kept_player()

    assert delete_account(player.account, actor=player.account).player_kept

    _assert_cleared(player)


def test_account_deletion_works_after_a_removal() -> None:
    player = _kept_player()
    update_profile(
        player=player, actor=player.account, changes={"estimated_rating": None}
    )

    assert delete_account(player.account, actor=player.account).player_kept

    _assert_cleared(player)


def test_the_under_13_removal_clears_it_and_records_the_names_only() -> None:
    player = _kept_player()

    assert remove_underage_player(player, moderator=_moderator()).player_kept

    _assert_cleared(player)
    event = AuditEvent.objects.get(action="player.underage_remove")
    assert event.after is not None
    assert {"estimated_rating", "estimated_rating_given_at"} <= set(
        event.after["fields"]
    )
    assert "3.25" not in json.dumps([event.before, event.after])
