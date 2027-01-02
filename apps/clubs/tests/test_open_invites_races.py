"""An accept of an invite that waits for a removal or a cancel follows it
(ADR 0186).

Real transactions on two connections: the accept starts while the first
change is not committed, and Postgres reports that it waits. Made-up data
only.
"""

import threading
from collections.abc import Callable

import pytest
from django.db import connection, transaction

from apps.accounts.deletion import delete_account
from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.audit.access import delete_access_row
from apps.audit.models import AuditEvent
from apps.clubs.club_self_service import accept_club_invite, cancel_invite
from apps.clubs.invites import hash_invite_key, invite_handle
from apps.clubs.models import Club, ClubInvite, ClubRole
from apps.clubs.self_service import NotFound
from apps.clubs.tests.factories import (
    ClubFactory,
    ClubInviteFactory,
    ClubRoleFactory,
    verify_login_address,
)
from apps.clubs.tests.locks import WAIT_SECONDS, wait_until_blocked_by_this_connection
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db(transaction=True)

KEY = "made-up-key"


@pytest.fixture(autouse=True)
def _no_audit_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    """The audit table refuses the teardown's flush once it has a row."""
    monkeypatch.setattr(AuditEvent.objects, "create", lambda **values: None)


def _admin(club: Club) -> User:
    account: User = verify_login_address(UserFactory.create(mfa=True))
    PlayerFactory.create(account=account)
    ClubRoleFactory.create(club=club, account=account)
    return account


def _in_turn(first: Callable[[], object], second: Callable[[], object]) -> object:
    """Commit ``first`` once ``second`` waits for it, and return what
    ``second`` raised."""
    raised: list[object] = []

    def run() -> None:
        try:
            second()
            raised.append(None)
        except NotFound as error:
            raised.append(error)
        finally:
            connection.close()

    thread = threading.Thread(target=run)
    try:
        with transaction.atomic():
            first()
            thread.start()
            wait_until_blocked_by_this_connection()
    finally:
        thread.join(WAIT_SECONDS)
    [outcome] = raised
    return outcome


def test_an_accept_that_waits_for_a_staff_removal_is_refused() -> None:
    club = ClubFactory.create()
    sender, removed = _admin(club), _admin(club)
    ClubInviteFactory.create(
        club=club,
        invited_by=sender,
        email=removed.email,
        key_hash=hash_invite_key(KEY),
    )
    role = ClubRole.objects.get(account=removed)

    outcome = _in_turn(
        lambda: delete_access_row(role, actor=None),
        lambda: accept_club_invite(KEY, actor=removed),
    )

    assert isinstance(outcome, NotFound)
    assert not ClubRole.objects.filter(account=removed).exists()


def test_an_accept_that_waits_for_a_cancel_is_refused() -> None:
    club = ClubFactory.create()
    admin = _admin(club)
    invitee = verify_login_address(UserFactory.create())
    PlayerFactory.create(account=invitee)
    invite = ClubInviteFactory.create(
        club=club,
        invited_by=admin,
        email=invitee.email,
        key_hash=hash_invite_key(KEY),
    )

    outcome = _in_turn(
        lambda: cancel_invite(club.pk, invite_handle(invite), actor=admin),
        lambda: accept_club_invite(KEY, actor=invitee),
    )

    assert isinstance(outcome, NotFound)
    assert not ClubRole.objects.filter(account=invitee).exists()


def test_two_admins_of_the_same_clubs_are_deleted_in_turn() -> None:
    clubs = [ClubFactory.create(), ClubFactory.create()]
    first, second = _admin(clubs[0]), _admin(clubs[1])
    ClubRoleFactory.create(club=clubs[1], account=first)
    ClubRoleFactory.create(club=clubs[0], account=second)
    kept = UserFactory.create()
    for club in clubs:
        ClubInviteFactory.create(club=club, invited_by=kept)
    removed = {first.pk, second.pk}

    outcome = _in_turn(
        lambda: delete_account(first, actor=first),
        lambda: delete_account(second, actor=second),
    )

    assert outcome is None
    assert not ClubRole.objects.exists()
    assert [set(i.refused_account_ids) for i in ClubInvite.objects.all()] == [
        removed,
        removed,
    ]
