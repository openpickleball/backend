"""A take down and a change that names the same Club at the same moment
(#888, ADR 0171): a change that waited for the take down is refused, and a
take down that waited for a report closes it.

Real transactions on two connections, each order certain, as in
``test_close_organizer_races``. Made-up data only.
"""

import threading
from collections.abc import Callable

import pytest
from django.core.exceptions import ValidationError
from django.db import connection, transaction

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory, enroll_totp
from apps.audit.models import AuditEvent
from apps.clubs.club_moderation import take_down_club
from apps.clubs.club_reports import (
    ClubReportExists,
    ClubReportRefused,
    report_club,
)
from apps.clubs.club_self_service import accept_club_invite
from apps.clubs.invites import hash_invite_key
from apps.clubs.models import Club, ClubReport, ClubReportReason, ClubRole
from apps.clubs.self_service import NotFound
from apps.clubs.tests.factories import (
    ClubFactory,
    ClubInviteFactory,
    ClubRoleFactory,
    verify_login_address,
)
from apps.clubs.tests.locks import WAIT_SECONDS, wait_until_blocked_by_this_connection
from apps.matches.permissions import MatchPermissionDenied
from apps.matches.services import hold_direct_authority
from apps.matches.tests.factories import direct_application
from apps.partners.tests.factories import ClubApplicationGrantFactory
from apps.players.models import Player
from apps.players.services import update_profile
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db(transaction=True)

REASON = "Made-up moderator reason."
REFUSED = (
    ClubReportExists,
    ClubReportRefused,
    MatchPermissionDenied,
    NotFound,
    ValidationError,
)

# Prepared before either transaction starts, and returns the change to make.
Change = Callable[[], object]


@pytest.fixture(autouse=True)
def _no_audit_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    """The audit table refuses the teardown's flush once it has a row."""
    monkeypatch.setattr(AuditEvent.objects, "create", lambda **values: None)


@pytest.fixture
def club() -> Club:
    made: Club = ClubFactory.create()
    return made


def _take_down(club: Club) -> Change:
    # A superuser: the flush between these tests empties the group's
    # permissions.
    actor: User = UserFactory.create(is_staff=True, is_superuser=True)
    return lambda: take_down_club(club.pk, actor=actor, reason=REASON)


def _home_club(club: Club) -> Change:
    player = PlayerFactory.create()

    def change() -> None:
        with transaction.atomic():
            update_profile(
                player=player, actor=player.account, changes={"home_club": club}
            )

    return change


def _direct_match(club: Club) -> Change:
    application = direct_application()
    ClubApplicationGrantFactory.create(club=club, application=application)

    def change() -> None:
        with transaction.atomic():
            hold_direct_authority(application, club_id=club.pk)

    return change


def _accept_invite(club: Club) -> Change:
    sender = UserFactory.create()
    enroll_totp(sender)
    ClubRoleFactory.create(club=club, account=sender)
    invitee = PlayerFactory.create().account
    verify_login_address(invitee)
    ClubInviteFactory.create(
        club=club,
        email=invitee.email,
        invited_by=sender,
        key_hash=hash_invite_key("made-up-key"),
    )
    return lambda: accept_club_invite("made-up-key", actor=invitee)


def _report(club: Club) -> Change:
    account = PlayerFactory.create().account
    return lambda: report_club(
        club.pk, actor=account, reason=ClubReportReason.DUPLICATE
    )


def _run_in_turn(first: Change, second: Change) -> BaseException | None:
    """Run ``first``, then ``second`` on another connection, and commit
    ``first`` once ``second`` waits for it. Returns what ``second`` raised."""
    raised: list[BaseException | None] = []

    def run() -> None:
        try:
            second()
            raised.append(None)
        except REFUSED as error:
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
        # Never outlives the test, whose patches keep the audit table empty.
        if thread.ident is not None:
            thread.join(timeout=WAIT_SECONDS)
    [result] = raised
    return result


RIVALS = [_home_club, _direct_match, _accept_invite, _report]


@pytest.mark.parametrize("rival", RIVALS)
def test_a_change_that_waited_for_the_take_down_is_refused(
    rival: Callable[[Club], Change], club: Club
) -> None:
    change = rival(club)
    roles = ClubRole.objects.count()

    raised = _run_in_turn(_take_down(club), second=change)

    assert isinstance(raised, REFUSED)
    club.refresh_from_db()
    assert club.taken_down_at is not None
    assert not Player.objects.filter(home_club=club).exists()
    assert not ClubReport.objects.exists()
    assert ClubRole.objects.count() == roles


@pytest.mark.parametrize("rival", RIVALS)
def test_a_take_down_waits_for_a_change_that_came_first(
    rival: Callable[[Club], Change], club: Club
) -> None:
    raised = _run_in_turn(rival(club), second=_take_down(club))

    assert raised is None
    club.refresh_from_db()
    assert club.taken_down_at is not None
    assert not ClubReport.objects.filter(closed_at__isnull=True).exists()
    assert ClubReport.objects.count() == (1 if rival is _report else 0)


def test_two_reports_by_one_account_at_once_store_one(club: Club) -> None:
    change = _report(club)

    raised = _run_in_turn(change, second=change)

    assert isinstance(raised, ClubReportExists)
    assert ClubReport.objects.count() == 1


def test_two_take_downs_at_once_take_it_down_once(club: Club) -> None:
    results: list[object] = []
    first, second = _take_down(club), _take_down(club)

    raised = _run_in_turn(
        lambda: results.append(first()), second=lambda: results.append(second())
    )

    assert raised is None
    assert results == [True, False]
