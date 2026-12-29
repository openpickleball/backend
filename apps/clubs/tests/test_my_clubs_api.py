"""The signed-in Account's own Clubs at GET /api/v1/clubs (#643).

``list_my_clubs`` lists the Clubs the Account is an admin of, each with
its public profile, ordered by OPEN Code. Made-up data only.
"""

import json
from collections.abc import Iterator
from typing import Any

import pytest
from allauth.account.models import EmailAddress
from django.core.cache import cache
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory, enroll_totp
from apps.clubs.models import Club
from apps.clubs.tests.factories import ClubFactory, ClubRoleFactory
from apps.emails.models import QueuedEmail
from apps.players.tests.factories import PlayerFactory
from config.api import api

pytestmark = pytest.mark.django_db

BASE = "/api/v1/clubs"


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    """The API throttles use the cache."""
    cache.clear()
    yield
    cache.clear()


def _account(*, mfa: bool = True, player: bool = True) -> User:
    account: User = UserFactory.create()
    EmailAddress.objects.create(
        user=account, email=account.email, verified=True, primary=True
    )
    if mfa:
        enroll_totp(account)
    if player:
        PlayerFactory.create(account=account)
    return account


def _send(account: User | None, method: str, path: str, body: object = None) -> Any:
    client = Client()
    if account is not None:
        client.force_login(account)
    kwargs: dict[str, Any] = {}
    if body is not None:
        kwargs = {"data": json.dumps(body), "content_type": "application/json"}
    return getattr(client, method)(path, **kwargs)


def _admin_of(club: Club, account: User | None = None) -> User:
    account = account or _account()
    ClubRoleFactory.create(club=club, account=account)
    return account


def _club_out(club: Club) -> dict[str, Any]:
    club.refresh_from_db()
    return {
        "club": club.public_code,
        "name": club.name,
        "city": club.city,
        "region": club.region,
        "taken_down": False,
        "picture": None,
    }


def _clubs_out_of_code_order() -> list[Club]:
    """At least three Clubs whose row order is not their OPEN Code order,
    so a list that ignores the code order shows."""
    clubs: list[Club] = []
    for _ in range(50):
        clubs.append(ClubFactory.create())
        codes = [club.public_code for club in clubs]
        if len(clubs) >= 3 and codes != sorted(codes):
            return clubs
    raise AssertionError("no Clubs out of code order after 50 tries")


def test_lists_the_accounts_own_clubs_ordered_by_code() -> None:
    account = _account()
    clubs = _clubs_out_of_code_order()
    for club in clubs:
        _admin_of(club, account)
    by_pk = [club.public_code for club in sorted(clubs, key=lambda c: c.pk)]
    assert by_pk != sorted(by_pk)

    response = _send(account, "get", BASE)

    assert response.status_code == 200
    expected = sorted((_club_out(club) for club in clubs), key=lambda c: c["club"])
    assert response.json() == expected


def test_signed_out_is_401() -> None:
    response = _send(None, "get", BASE)

    assert response.status_code == 401
    assert response.json()["code"] == "unauthorized"


def test_an_account_without_mfa_gets_its_clubs() -> None:
    account = _account(mfa=False)
    club = ClubFactory.create()
    _admin_of(club, account)

    response = _send(account, "get", BASE)

    assert response.status_code == 200
    assert response.json() == [_club_out(club)]


def test_another_accounts_club_is_never_listed_and_no_admin_is_named() -> None:
    account = _account()
    shared = ClubFactory.create()
    _admin_of(shared, account)
    other = _admin_of(shared)
    _admin_of(ClubFactory.create(), other)

    response = _send(account, "get", BASE)

    assert response.status_code == 200
    assert response.json() == [_club_out(shared)]
    assert set(response.json()[0]) == {
        "club",
        "name",
        "city",
        "region",
        "taken_down",
        "picture",
    }
    text = response.content.decode()
    assert other.email not in text
    assert account.email not in text
    assert other.player.public_code not in text
    assert account.player.public_code not in text


@pytest.mark.parametrize("player", [True, False])
def test_an_account_with_no_club_roles_gets_an_empty_list(player: bool) -> None:
    ClubRoleFactory.create()
    account = _account(player=player)

    response = _send(account, "get", BASE)

    assert (response.status_code, response.json()) == (200, [])


def test_a_created_club_shows_up() -> None:
    account = _account()
    created = _send(account, "post", BASE, {"name": "Made-up Courts"})
    assert created.status_code == 201

    response = _send(account, "get", BASE)

    assert response.json() == [created.json()]


def test_an_accepted_invite_shows_the_club() -> None:
    club = ClubFactory.create()
    admin = _admin_of(club)
    invitee = _account(mfa=False)
    sent = _send(
        admin, "post", f"{BASE}/{club.public_code}/invites", {"email": invitee.email}
    )
    assert sent.status_code == 202
    body = QueuedEmail.objects.filter(to=invitee.email).latest("pk").body
    key = body.split("/clubs/invites/")[1].split()[0]
    assert _send(invitee, "get", BASE).json() == []

    accepted = _send(invitee, "post", f"{BASE}/invites/accept", {"key": key})

    assert accepted.status_code == 200
    assert _send(invitee, "get", BASE).json() == [_club_out(club)]


def test_a_removed_admin_no_longer_sees_the_club() -> None:
    club = ClubFactory.create()
    admin = _admin_of(club)
    other = _admin_of(club)
    assert _send(other, "get", BASE).json() == [_club_out(club)]

    removed = _send(
        admin, "delete", f"{BASE}/{club.public_code}/admins/{other.player.public_code}"
    )

    assert removed.status_code == 204
    assert _send(other, "get", BASE).json() == []
    assert _send(admin, "get", BASE).json() == [_club_out(club)]


def _queries_for(account: User) -> int:
    client = Client()
    client.force_login(account)
    with CaptureQueriesContext(connection) as queries:
        response = client.get(BASE)
    assert response.status_code == 200
    return len(queries)


def test_the_query_count_does_not_grow_with_the_clubs() -> None:
    one = _account()
    _admin_of(ClubFactory.create(), one)
    five = _account()
    for _ in range(5):
        _admin_of(ClubFactory.create(), five)

    assert _queries_for(one) == _queries_for(five)


def test_get_club_still_reads_one_club() -> None:
    club = ClubFactory.create()
    _admin_of(club)

    response = _send(_account(), "get", f"{BASE}/{club.public_code}")

    assert response.status_code == 200
    # Club members are off in tests (#884).
    assert response.json() == {
        **_club_out(club),
        "member_count": None,
        "is_member": False,
    }


def test_the_operation_is_in_the_api_document() -> None:
    schema = api.get_openapi_schema()
    operation = schema["paths"]["/api/v1/clubs"]["get"]

    assert operation["operationId"] == "list_my_clubs"
    assert operation["tags"] == ["clubs"]
    ok = operation["responses"][200]["content"]["application/json"]["schema"]
    assert ok == {
        "type": "array",
        "items": {"$ref": "#/components/schemas/ClubOut"},
        "title": "Response",
    }
