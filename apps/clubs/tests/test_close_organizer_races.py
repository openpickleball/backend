"""A close and a rival change of the same Organizer at the same moment
(#889): whichever commits first, no closed Organizer is verified, has an
open request, an Event, a grant, a member, or a Partner Application, or
keeps a name.

Real transactions on two connections. The first runs in the test's own
transaction, which commits only once Postgres reports that the second
waits for it, so each order is certain. Made-up data only.
"""

import threading
import time
from collections.abc import Callable
from typing import Any

import pytest
from django.core.exceptions import ValidationError
from django.db import connection, transaction

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.audit.access import save_access_row
from apps.audit.models import AuditEvent
from apps.clubs import self_service
from apps.clubs.club_self_service import grant_organizer
from apps.clubs.models import (
    REMOVED_ORGANIZER_NAME,
    ClubOrganizerGrant,
    EvidenceLevel,
    MemberRole,
    Organizer,
    OrganizerMember,
)
from apps.clubs.self_service import (
    Conflict,
    NotFound,
    close_organizer,
    rename_organizer,
    request_verification,
)
from apps.clubs.services import VerificationEvidenceRefused, verify_organizer
from apps.clubs.tests.factories import (
    ClubFactory,
    ClubRoleFactory,
    OrganizerFactory,
    OrganizerMemberFactory,
    request_form,
    verification_request,
)
from apps.events.services import save_event
from apps.events.tests.factories import EventFactory
from apps.partners.models import OrganizerApplicationGrant
from apps.partners.tests.factories import PartnerApplicationFactory

pytestmark = pytest.mark.django_db(transaction=True)

NAME = "Made-up Riverside Ladder"
REFUSED = (NotFound, ValidationError, VerificationEvidenceRefused)
WAIT_SECONDS = 30


@pytest.fixture(autouse=True)
def _no_audit_rows_or_checks(monkeypatch: pytest.MonkeyPatch) -> None:
    """The audit table refuses the teardown's flush once it has a row, and
    a committed request would queue its evidence checks."""
    monkeypatch.setattr(AuditEvent.objects, "create", lambda **values: None)
    monkeypatch.setattr(self_service, "queue_checks", lambda request_id: None)


def _admin_of(organizer: Organizer) -> User:
    account: User = UserFactory.create()
    OrganizerMemberFactory.create(
        organizer=organizer, account=account, role=MemberRole.ADMIN
    )
    return account


# Each rival is prepared before either transaction starts, with the
# Organizer as its caller loaded it then, and returns the change to make.
Change = Callable[[], object]


def _verify(organizer: Organizer, admin: User) -> Change:
    moderator = UserFactory.create(is_staff=True, is_superuser=True)
    return lambda: verify_organizer(
        organizer, actor=moderator, evidence_level=EvidenceLevel.BASIC
    )


def _request(organizer: Organizer, admin: User) -> Change:
    form = request_form()
    return lambda: request_verification(organizer.pk, actor=admin, form=form)


def _event(organizer: Organizer, admin: User) -> Change:
    event = EventFactory.build(organizer=organizer)
    return lambda: save_event(event, actor=admin)


def _application(organizer: Organizer, admin: User) -> Change:
    application = PartnerApplicationFactory.build(
        organizer=organizer, user=UserFactory.create()
    )
    return application.save


def _application_grant(organizer: Organizer, admin: User) -> Change:
    grant = OrganizerApplicationGrant(
        organizer=organizer, application=PartnerApplicationFactory.create()
    )
    return lambda: save_access_row(grant, actor=admin)


def _club_grant(organizer: Organizer, admin: User) -> Change:
    role = ClubRoleFactory.create(account__mfa=True)
    code = organizer.public_code
    return lambda: grant_organizer(role.club_id, code, actor=role.account)


def _staff_club_grant(organizer: Organizer, admin: User) -> Change:
    grant = ClubOrganizerGrant(club=ClubFactory.create(), organizer=organizer)
    return lambda: save_access_row(grant, actor=None)


def _member(organizer: Organizer, admin: User) -> Change:
    member = OrganizerMember(
        organizer=organizer,
        account=UserFactory.create(),
        role=MemberRole.MATCH_MANAGER,
    )
    return lambda: save_access_row(member, actor=None)


def _rename(organizer: Organizer, admin: User) -> Change:
    return lambda: rename_organizer(organizer.pk, actor=admin, name="Made-up New Name")


def _stale_save(organizer: Organizer, admin: User) -> Change:
    return organizer.save


Rival = Callable[[Organizer, User], Change]
# A rival that commits first and puts the Organizer in use: the close's
# code. After any other, the close goes through and removes what it made.
IN_USE: list[tuple[Rival, str]] = [
    (_verify, "already_verified"),
    (_request, "request_open"),
    (_event, "organizer_has_events"),
    (_application, "organizer_owns_application"),
]
REMOVED: list[Rival] = [
    _application_grant,
    _club_grant,
    _staff_club_grant,
    _member,
    _rename,
    _stale_save,
]


def _wait_until_blocked_by_this_connection() -> None:
    deadline = time.monotonic() + WAIT_SECONDS
    while time.monotonic() < deadline:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT count(*) FROM pg_locks "
                "WHERE NOT granted AND pg_backend_pid() = ANY(pg_blocking_pids(pid))"
            )
            [waiting] = cursor.fetchone()
        if waiting:
            return
        time.sleep(0.02)
    raise AssertionError("The second change never waited for the first.")


def _run_in_turn(first: Change, second: Change) -> BaseException | None:
    """Run ``first``, then ``second`` on another connection, and commit
    ``first`` once ``second`` waits for it. Returns what ``second`` raised."""
    raised: list[BaseException | None] = []

    def run() -> None:
        try:
            second()
            raised.append(None)
        except (*REFUSED, Conflict) as error:
            raised.append(error)
        finally:
            connection.close()

    thread = threading.Thread(target=run)
    try:
        with transaction.atomic():
            first()
            thread.start()
            _wait_until_blocked_by_this_connection()
    finally:
        # Never outlives the test, whose patches keep the audit table empty.
        if thread.ident is not None:
            thread.join(timeout=WAIT_SECONDS)
    [result] = raised
    return result


def _uses(organizer: Organizer) -> dict[str, Any]:
    organizer.refresh_from_db()
    return {
        "verified": organizer.is_verified,
        "open_requests": organizer.verification_requests.filter(
            closed_at__isnull=True
        ).count(),
        "events": organizer.events.count(),
        "applications": organizer.partner_applications.count(),
        "application_grants": organizer.application_grants.count(),
        "club_grants": organizer.club_grants.count(),
        "members": organizer.members.count(),
    }


def _assert_closed_and_unused(organizer: Organizer) -> None:
    uses = _uses(organizer)
    assert organizer.is_closed
    assert organizer.name == REMOVED_ORGANIZER_NAME
    assert not any(uses.values()), uses


@pytest.mark.parametrize("rival", [*(rival for rival, _ in IN_USE), *REMOVED])
def test_a_change_that_waited_for_the_close_is_refused(rival: Rival) -> None:
    organizer = OrganizerFactory.create(name=NAME)
    admin = _admin_of(organizer)
    change = rival(Organizer.objects.get(pk=organizer.pk), admin)

    raised = _run_in_turn(
        lambda: close_organizer(organizer.pk, actor=admin), second=change
    )

    assert isinstance(raised, REFUSED)
    _assert_closed_and_unused(organizer)


@pytest.mark.parametrize(("rival", "code"), IN_USE)
def test_a_close_that_waited_for_a_use_is_refused(rival: Rival, code: str) -> None:
    organizer = OrganizerFactory.create(name=NAME)
    admin = _admin_of(organizer)
    if rival is _verify:
        verification_request(organizer)
    change = rival(Organizer.objects.get(pk=organizer.pk), admin)

    raised = _run_in_turn(
        change, second=lambda: close_organizer(organizer.pk, actor=admin)
    )

    assert isinstance(raised, Conflict)
    assert raised.code == code
    organizer.refresh_from_db()
    assert not organizer.is_closed
    assert organizer.name == NAME


@pytest.mark.parametrize("rival", REMOVED)
def test_a_close_that_waited_removes_what_the_change_made(rival: Rival) -> None:
    organizer = OrganizerFactory.create(name=NAME)
    admin = _admin_of(organizer)
    change = rival(Organizer.objects.get(pk=organizer.pk), admin)

    raised = _run_in_turn(
        change, second=lambda: close_organizer(organizer.pk, actor=admin)
    )

    assert raised is None
    _assert_closed_and_unused(organizer)


def test_two_closes_at_once_close_it_once() -> None:
    organizer = OrganizerFactory.create(name=NAME)
    admin, other = _admin_of(organizer), _admin_of(organizer)

    raised = _run_in_turn(
        lambda: close_organizer(organizer.pk, actor=admin),
        second=lambda: close_organizer(organizer.pk, actor=other),
    )

    assert isinstance(raised, NotFound)
    _assert_closed_and_unused(organizer)
