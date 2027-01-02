"""An invite is stored, counted, and listed the same way for every address
(ADR 0186).

An admin who invites an address sees the same answer, the same open
invite, the same count toward the limit, and the same Audit Event whether
or not the address is a current member's. Only the email differs: a
member gets none. Each test compares a member's address with one that has
no Account. Made-up data only.
"""

from collections.abc import Callable, Iterator
from typing import Any

import pytest
from django.core.cache import cache
from django.test import Client

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory, enroll_totp
from apps.audit.models import AuditEvent
from apps.clubs.models import ClubInvite, MemberRole, OrganizerInvite
from apps.clubs.tests.factories import (
    ClubFactory,
    ClubRoleFactory,
    OrganizerFactory,
    OrganizerMemberFactory,
    verify_login_address,
)
from apps.emails.models import QueuedEmail
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

UNKNOWN = "made.up.unknown@example.com"
FRESH = "made.up.fresh@example.com"


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


def _account() -> User:
    account: User = verify_login_address(UserFactory.create())
    enroll_totp(account)
    PlayerFactory.create(account=account)
    return account


class _World:
    """An Organizer or a Club with an admin, who acts, and a member."""

    def __init__(self, kind: str) -> None:
        self.kind = kind
        admin, self.member = _account(), _account()
        if kind == "organizer":
            target: Any = OrganizerFactory.create()
            OrganizerMemberFactory.create(
                organizer=target, account=admin, role=MemberRole.ADMIN
            )
            OrganizerMemberFactory.create(organizer=target, account=self.member)
            self.path = f"/api/v1/organizer/organizers/{target.public_code}/invites"
        else:
            target = ClubFactory.create()
            ClubRoleFactory.create(club=target, account=admin)
            ClubRoleFactory.create(club=target, account=self.member)
            self.path = f"/api/v1/clubs/{target.public_code}/invites"
        self.client = Client()
        self.client.force_login(admin)

    def address(self, who: str) -> str:
        return self.member.email if who == "member" else UNKNOWN

    def invite(self, address: str) -> tuple[int, Any]:
        body = {"email": address}
        if self.kind == "organizer":
            body["role"] = "admin"
        response = self.client.post(self.path, body, content_type="application/json")
        return response.status_code, response.json()

    def listed(self) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = self.client.get(self.path).json()
        return rows

    def events(self) -> list[tuple[Any, Any]]:
        return list(
            AuditEvent.objects.filter(action=f"{self.kind}_invite.create").values_list(
                "before", "after"
            )
        )


def _for_both(kind: str, act: Callable[[_World, str], Any]) -> tuple[Any, Any]:
    """What ``act`` gives for a member's address and for an unknown one,
    each in the same new Organizer or Club."""
    world = _World(kind)
    answers = []
    for who in ("member", "unknown"):
        OrganizerInvite.objects.all().delete()
        ClubInvite.objects.all().delete()
        answers.append(act(world, world.address(who)))
    return answers[0], answers[1]


KINDS = pytest.mark.parametrize("kind", ["organizer", "club"])


@KINDS
def test_every_address_counts_toward_the_limit(kind: str, settings: Any) -> None:
    settings.ORGANIZER_OPEN_INVITES_LIMIT = 1
    settings.CLUB_OPEN_INVITES_LIMIT = 1

    member, unknown = _for_both(
        kind, lambda world, address: [world.invite(address), world.invite(FRESH)]
    )

    assert [status for status, _ in unknown] == [202, 409]
    assert member == unknown


@KINDS
def test_every_address_makes_one_open_invite(kind: str) -> None:
    def act(world: _World, address: str) -> Any:
        world.invite(address)
        world.invite(address.upper())
        rows = world.listed()
        return [
            {
                key: value
                for key, value in row.items()
                if key not in ("invite", "created_at", "expires_at")
            }
            for row in rows
        ]

    member, unknown = _for_both(kind, act)

    assert len(unknown) == 1
    assert member == unknown


@KINDS
def test_every_address_records_the_same_event(kind: str) -> None:
    def act(world: _World, address: str) -> Any:
        before = len(world.events())
        world.invite(address)
        return world.events()[before:]

    member, unknown = _for_both(kind, act)

    assert len(unknown) == 1
    assert member == unknown


@KINDS
def test_a_members_invite_is_canceled_like_any_other(kind: str) -> None:
    def act(world: _World, address: str) -> Any:
        world.invite(address)
        return [
            world.client.delete(f"{world.path}/{row['invite']}").status_code
            for row in world.listed()
        ]

    member, unknown = _for_both(kind, act)

    assert unknown == [204]
    assert member == unknown


@KINDS
def test_only_an_address_that_is_no_members_gets_an_email(kind: str) -> None:
    def act(world: _World, address: str) -> Any:
        world.invite(address)
        return QueuedEmail.objects.filter(to=address).count()

    assert _for_both(kind, act) == (0, 1)
