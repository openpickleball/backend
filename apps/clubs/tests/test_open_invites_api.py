"""Admins read and cancel the open invites of their Organizer or Club (ADR
0186).

Both kinds answer alike, so each test runs for both. No answer, Audit
Event, or stored value the API gives names the invited address. Made-up
data only.
"""

import json
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

import pytest
from django.core.cache import cache
from django.test import Client
from django.utils import timezone

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory, enroll_totp
from apps.audit.models import AuditEvent
from apps.clubs import club_self_service, self_service
from apps.clubs.invites import hash_invite_key, invite_handle
from apps.clubs.models import ClubInvite, MemberRole, OrganizerInvite
from apps.clubs.self_service import NotFound
from apps.clubs.tests.factories import (
    ClubFactory,
    ClubInviteFactory,
    ClubRoleFactory,
    OrganizerFactory,
    OrganizerInviteFactory,
    OrganizerMemberFactory,
    taken_down_club,
    verify_login_address,
)
from apps.players.tests.factories import PlayerFactory
from apps.public_ids.api import PublicCodePath
from apps.public_ids.codes import CodeType

pytestmark = pytest.mark.django_db

API = "/api/v1"
NOT_FOUND = {"code": "not_found", "message": "Not found.", "errors": []}


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


def _account(*, mfa: bool = True) -> User:
    account: User = verify_login_address(UserFactory.create())
    if mfa:
        enroll_totp(account)
    PlayerFactory.create(account=account)
    return account


@dataclass
class Scope:
    """An Organizer or a Club with one admin."""

    kind: str
    target: Any
    admin: User

    @property
    def path(self) -> str:
        root = "organizer/organizers" if self.kind == "organizer" else "clubs"
        return f"{API}/{root}/{self.target.public_code}/invites"

    @property
    def unknown_path(self) -> str:
        code_type = CodeType.ORGANIZER if self.kind == "organizer" else CodeType.CLUB
        return self.path.replace(
            self.target.public_code, PublicCodePath(code_type).example
        )

    def invite(self, **kwargs: Any) -> Any:
        kwargs.setdefault("invited_by", self.admin)
        factory: Any = (
            OrganizerInviteFactory if self.kind == "organizer" else ClubInviteFactory
        )
        return factory.create(**{self.kind: self.target}, **kwargs)

    def accept(self, key: str, actor: User) -> None:
        if self.kind == "organizer":
            self_service.accept_invite(key, actor=actor)
        else:
            club_self_service.accept_club_invite(key, actor=actor)

    def count(self) -> int:
        if self.kind == "organizer":
            return OrganizerInvite.objects.count()
        return ClubInvite.objects.count()


def _scope(kind: str) -> Scope:
    admin = _account()
    if kind == "organizer":
        organizer = OrganizerFactory.create()
        OrganizerMemberFactory.create(
            organizer=organizer, account=admin, role=MemberRole.ADMIN
        )
        return Scope(kind, organizer, admin)
    club = ClubFactory.create()
    ClubRoleFactory.create(club=club, account=admin)
    return Scope(kind, club, admin)


@pytest.fixture(params=["organizer", "club"])
def scope(request: pytest.FixtureRequest) -> Scope:
    return _scope(request.param)


def _client(account: User) -> Client:
    client = Client()
    client.force_login(account)
    return client


def test_an_admin_reads_every_open_invite_newest_first(scope: Scope) -> None:
    other = _account()
    mine = scope.invite()
    theirs = scope.invite(invited_by=other)
    scope.invite(expires_at=timezone.now() - timedelta(minutes=1))
    Scope(scope.kind, _scope(scope.kind).target, scope.admin).invite()

    response = _client(scope.admin).get(scope.path)

    assert response.status_code == 200
    first, second = response.json()
    expected = {
        "invite": invite_handle(theirs),
        "invited_by": other.player.public_code,
        "invited_by_name": other.player.display_name,
        "you": False,
    }
    if scope.kind == "organizer":
        expected["role"] = "match_manager"
    assert set(first) == {*expected, "created_at", "expires_at"}
    assert {key: first[key] for key in expected} == expected
    assert (second["invite"], second["you"]) == (invite_handle(mine), True)


def test_the_list_never_shows_the_address_or_a_row_id(scope: Scope) -> None:
    invite = scope.invite(email="made.up.hidden@example.com")

    text = _client(scope.admin).get(scope.path).content.decode()

    assert "hidden" not in text
    assert invite.key_hash not in text
    [row] = json.loads(text)
    assert len(row["invite"]) == 32


def test_a_sender_with_no_player_or_inactive_shows_as_a_member_does(
    scope: Scope,
) -> None:
    inactive = _account()
    scope.invite(invited_by=UserFactory.create())
    scope.invite(invited_by=inactive)
    User.objects.filter(pk=inactive.pk).update(is_active=False)

    first, second = _client(scope.admin).get(scope.path).json()

    assert (first["invited_by"], first["invited_by_name"]) == (
        inactive.player.public_code,
        None,
    )
    assert (second["invited_by"], second["invited_by_name"]) == (None, None)


def test_an_admin_cancels_an_invite_another_admin_sent(scope: Scope) -> None:
    invitee = _account()
    invite = scope.invite(
        invited_by=_account(), email=invitee.email, key_hash=hash_invite_key("made-up")
    )
    kept = scope.invite()
    client = _client(scope.admin)

    response = client.delete(f"{scope.path}/{invite_handle(invite)}")

    assert response.status_code == 204
    assert [row["invite"] for row in client.get(scope.path).json()] == [
        invite_handle(kept)
    ]
    with pytest.raises(NotFound):
        scope.accept("made-up", invitee)
    event = AuditEvent.objects.get(action=f"{scope.kind}_invite.cancel")
    expected = {scope.kind: scope.target.public_code}
    if scope.kind == "organizer":
        expected["role"] = "match_manager"
    assert event.before == expected
    assert event.after is None
    assert event.actor_user_id == scope.admin.pk


def test_what_names_no_open_invite_here_is_one_404(scope: Scope) -> None:
    elsewhere = Scope(scope.kind, _scope(scope.kind).target, scope.admin)
    used = scope.invite()
    used.delete()
    handles = [
        "0" * 32,
        "x",
        "made-up%20%C3%A9",
        str(scope.invite().pk),
        invite_handle(used),
        invite_handle(elsewhere.invite()),
        invite_handle(scope.invite(expires_at=timezone.now() - timedelta(minutes=1))),
    ]
    before = scope.count()
    client = _client(scope.admin)

    for handle in handles:
        response = client.delete(f"{scope.path}/{handle}")
        assert (response.status_code, response.json()) == (404, NOT_FOUND), handle

    assert scope.count() == before
    assert not AuditEvent.objects.filter(action__endswith="_invite.cancel").exists()


def test_anyone_else_gets_the_unknown_codes_404(scope: Scope) -> None:
    invite = scope.invite()
    handle = invite_handle(invite)
    outsider = _client(_account())
    admin = _client(scope.admin)

    for response in (
        outsider.get(scope.path),
        outsider.delete(f"{scope.path}/{handle}"),
        admin.get(scope.unknown_path),
        admin.delete(f"{scope.unknown_path}/{handle}"),
    ):
        assert (response.status_code, response.json()) == (404, NOT_FOUND)
    assert scope.count() == 1


def test_a_match_manager_neither_reads_nor_cancels() -> None:
    scope = _scope("organizer")
    handle = invite_handle(scope.invite())
    manager = _account()
    OrganizerMemberFactory.create(organizer=scope.target, account=manager)
    client = _client(manager)

    assert client.get(scope.path).status_code == 404
    assert client.delete(f"{scope.path}/{handle}").status_code == 404


def test_both_need_sign_in_and_mfa(scope: Scope) -> None:
    handle = invite_handle(scope.invite())
    no_mfa = _client(_account(mfa=False))

    for client, status in ((Client(), 401), (no_mfa, 403)):
        assert client.get(scope.path).status_code == status
        assert client.delete(f"{scope.path}/{handle}").status_code == status


def test_the_admins_of_a_taken_down_club_read_and_cancel() -> None:
    club = taken_down_club()
    admin = _account()
    ClubRoleFactory.create(club=club, account=admin)
    scope = Scope("club", club, admin)
    handle = invite_handle(scope.invite())
    client = _client(admin)

    assert [row["invite"] for row in client.get(scope.path).json()] == [handle]
    assert client.delete(f"{scope.path}/{handle}").status_code == 204
    assert not ClubInvite.objects.exists()


def test_a_replaced_invite_has_a_new_handle(scope: Scope) -> None:
    def send() -> None:
        address = "made.up.again@example.com"
        if scope.kind == "organizer":
            self_service.invite_member(
                scope.target.pk, actor=scope.admin, email=address, role="admin"
            )
        else:
            club_self_service.invite_admin(
                scope.target.pk, actor=scope.admin, email=address
            )

    client = _client(scope.admin)
    send()
    [first] = client.get(scope.path).json()
    send()
    [second] = client.get(scope.path).json()

    assert first["invite"] != second["invite"]
