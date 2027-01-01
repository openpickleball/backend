"""An invite open when a member is removed is not for that Account (ADR
0186).

Removing an Account from an Organizer or a Club ends its use of every
invite that is open there at that moment, whatever login address the
Account has later. Another Account can still accept such an invite, and a
new invite to the removed person works. Made-up data only.
"""

from collections.abc import Callable
from typing import Any

import pytest
from allauth.account.models import EmailAddress

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.audit.access import delete_access_row, save_access_row
from apps.clubs import club_self_service, self_service
from apps.clubs.models import (
    Club,
    ClubInvite,
    ClubRole,
    MemberRole,
    Organizer,
    OrganizerInvite,
    OrganizerMember,
)
from apps.clubs.self_service import NotFound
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

SECOND = "made.up.second@example.com"


def _account() -> User:
    account: User = verify_login_address(UserFactory.create(mfa=True))
    PlayerFactory.create(account=account)
    return account


def _use_address(account: User, address: str) -> User:
    """Give ``account`` the verified login address ``address``."""
    stored = User.objects.get(pk=account.pk)
    stored.email = address
    stored.save()
    EmailAddress.objects.filter(user=stored).delete()
    EmailAddress.objects.create(user=stored, email=address, verified=True, primary=True)
    return stored


class _OrganizerCase:
    """An Organizer with an admin and a match manager."""

    def __init__(self) -> None:
        self.organizer: Organizer = OrganizerFactory.create()
        self.admin, self.member = _account(), _account()
        OrganizerMemberFactory.create(
            organizer=self.organizer, account=self.admin, role=MemberRole.ADMIN
        )
        self.row: OrganizerMember = OrganizerMemberFactory.create(
            organizer=self.organizer, account=self.member
        )

    def invite(self, address: str) -> str:
        self_service.invite_member(
            self.organizer.pk, actor=self.admin, email=address, role="admin"
        )
        body = QueuedEmail.objects.filter(to=address).latest("pk").body
        return body.split("/organizer/invites/")[1].split()[0]

    def remove(self) -> None:
        self_service.remove_member(
            self.organizer.pk, self.member.player.public_code, actor=self.admin
        )

    def accept(self, key: str, actor: User) -> None:
        self_service.accept_invite(key, actor=actor)

    def belongs(self, account: User) -> bool:
        return OrganizerMember.objects.filter(
            organizer=self.organizer, account_id=account.pk
        ).exists()

    def open_invites(self) -> int:
        return OrganizerInvite.objects.count()


class _ClubCase:
    """A Club with two admins."""

    def __init__(self) -> None:
        self.club: Club = ClubFactory.create()
        self.admin, self.member = _account(), _account()
        ClubRoleFactory.create(club=self.club, account=self.admin)
        self.row: ClubRole = ClubRoleFactory.create(club=self.club, account=self.member)

    def invite(self, address: str) -> str:
        club_self_service.invite_admin(self.club.pk, actor=self.admin, email=address)
        body = QueuedEmail.objects.filter(to=address).latest("pk").body
        return body.split("/clubs/invites/")[1].split()[0]

    def remove(self) -> None:
        club_self_service.remove_admin(
            self.club.pk, self.member.player.public_code, actor=self.admin
        )

    def accept(self, key: str, actor: User) -> None:
        club_self_service.accept_club_invite(key, actor=actor)

    def belongs(self, account: User) -> bool:
        return ClubRole.objects.filter(club=self.club, account_id=account.pk).exists()

    def open_invites(self) -> int:
        return ClubInvite.objects.count()


CASES = pytest.mark.parametrize("case", [_OrganizerCase, _ClubCase])


def _by_service(case: Any) -> None:
    case.remove()


def _by_staff(case: Any) -> None:
    delete_access_row(case.row, actor=None)


def _by_a_move(case: Any) -> None:
    case.row.account = _account()
    save_access_row(case.row, actor=None)


@CASES
@pytest.mark.parametrize("removal", [_by_service, _by_staff, _by_a_move])
def test_a_removed_account_cannot_accept_an_invite_open_at_the_removal(
    case: Callable[[], Any], removal: Callable[[Any], None]
) -> None:
    scope = case()
    key = scope.invite(SECOND)
    removal(scope)
    removed = _use_address(scope.member, SECOND)

    with pytest.raises(NotFound):
        scope.accept(key, removed)

    assert not scope.belongs(removed)
    assert scope.open_invites() == 1


@CASES
def test_another_account_can_still_accept_it(case: Callable[[], Any]) -> None:
    scope = case()
    key = scope.invite(SECOND)
    scope.remove()
    invitee = _use_address(_account(), SECOND)

    scope.accept(key, invitee)

    assert scope.belongs(invitee)


@CASES
def test_a_new_invite_to_the_removed_person_works(case: Callable[[], Any]) -> None:
    scope = case()
    scope.invite(SECOND)
    scope.remove()
    removed = _use_address(scope.member, SECOND)

    scope.accept(scope.invite(SECOND), removed)

    assert scope.belongs(removed)
