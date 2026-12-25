"""A Club invite is not accepted while its sender is losing authority (#230).

Account deletion and TOTP removal lock the sender's Account
``FOR UPDATE`` and never lock the Club, so the Club lock alone does not
make an accept wait for them. While another connection holds the
sender's Account that way and then deactivates it or removes its Club
Role, an accept must wait for that transaction and then refuse. Those
cases run with Audit Events switched off (the audit table refuses the
teardown's flush once it has a row). The TOTP case removes it through
the real view, with its real Audit Events, so it also fails if the view's
own lock stops making an accept wait (#833). All run in real
transactions. Made-up data only.
"""

import threading
import time
from collections.abc import Callable, Iterator
from typing import Any

import pytest
from allauth.account.models import EmailAddress
from allauth.mfa.models import Authenticator
from django.db import connection, transaction

from apps.accounts import mfa_views
from apps.accounts.models import User
from apps.accounts.sessions import end_other_sessions
from apps.accounts.tests.factories import Enrollment, UserFactory, enroll_totp
from apps.accounts.tests.headless import BROWSER, PASSWORD, HeadlessSession
from apps.accounts.tests.social_overlap import OtherRequest, remove_audit_rows
from apps.audit import services as audit_services
from apps.clubs.club_self_service import accept_club_invite
from apps.clubs.invites import hash_invite_key, new_invite_key
from apps.clubs.models import Club, ClubRole
from apps.clubs.self_service import NotFound
from apps.clubs.tests.factories import ClubFactory, ClubInviteFactory, ClubRoleFactory
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db(transaction=True)

# How long the other connection holds the sender's Account before it
# changes it. An accept that does not wait finishes well inside it.
HOLD_SECONDS = 1.5


@pytest.fixture
def _audit_rows_removed(transactional_db: None) -> Iterator[None]:
    yield
    remove_audit_rows()


def _enrolled_account() -> tuple[User, Enrollment]:
    account: User = UserFactory.create(password=PASSWORD)
    EmailAddress.objects.create(
        user=account, email=account.email, verified=True, primary=True
    )
    enrollment = enroll_totp(account)
    PlayerFactory.create(account=account)
    return account, enrollment


def _account() -> User:
    account, _ = _enrolled_account()
    return account


def _invite(club: Club, sender: User, invitee: User) -> str:
    """An invite to ``club`` from ``sender``, one of its two admins."""
    ClubRoleFactory.create(club=club, account=sender)
    ClubRoleFactory.create(club=club, account=_account())
    key = new_invite_key()
    ClubInviteFactory.create(
        club=club,
        email=invitee.email,
        invited_by=sender,
        key_hash=hash_invite_key(key),
    )
    return key


def _deactivate(sender: User, club: Club) -> None:
    User.objects.filter(pk=sender.pk).update(is_active=False)


def _remove_role(sender: User, club: Club) -> None:
    ClubRole.objects.filter(club=club, account_id=sender.pk).delete()


@pytest.mark.parametrize("change", [_deactivate, _remove_role])
def test_an_accept_waits_for_the_sender_lock_then_refuses(
    monkeypatch: pytest.MonkeyPatch, change: Callable[[User, Club], None]
) -> None:
    monkeypatch.setattr(audit_services, "record_event", lambda **kwargs: None)
    club = ClubFactory.create()
    sender = _account()
    invitee = _account()
    key = _invite(club, sender, invitee)
    locked = threading.Event()

    def hold_sender() -> None:
        try:
            with transaction.atomic():
                list(User.objects.select_for_update().filter(pk=sender.pk))
                locked.set()
                time.sleep(HOLD_SECONDS)
                change(sender, club)
        finally:
            connection.close()

    other = threading.Thread(target=hold_sender)
    other.start()
    assert locked.wait(timeout=10)
    try:
        with pytest.raises(NotFound):
            accept_club_invite(key, actor=invitee)
    finally:
        other.join(timeout=30)

    assert not ClubRole.objects.filter(club=club, account=invitee).exists()


@pytest.mark.usefixtures("_audit_rows_removed")
def test_an_accept_waits_for_the_senders_totp_removal_then_refuses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    club = ClubFactory.create()
    sender, enrollment = _enrolled_account()
    invitee = _account()
    key = _invite(club, sender, invitee)
    session = HeadlessSession(BROWSER)
    first, second = enrollment.recovery_codes[:2]
    assert session.mfa_login(sender.email, first).status_code == 200
    assert session.mfa_reauthenticate(second).status_code == 200
    accept = OtherRequest(lambda: accept_club_invite(key, actor=invitee))

    def accept_then_end(*args: Any) -> None:
        # The view has removed the method and has not committed.
        accept.run()
        end_other_sessions(*args)

    monkeypatch.setattr(mfa_views, "end_other_sessions", accept_then_end)

    response = session.delete("account/authenticators/totp")

    assert response.status_code == 200, response.content
    assert isinstance(accept.result(), NotFound)
    assert accept.waited
    assert not Authenticator.objects.filter(user_id=sender.pk).exists()
    assert not ClubRole.objects.filter(club=club, account=invitee).exists()
