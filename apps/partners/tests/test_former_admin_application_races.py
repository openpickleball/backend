"""The end of an owner's admin role and another change of its application at
the same moment (ADR 0185): whichever commits first, no application acts
for the Organizer afterwards.

Real transactions on two connections, each order made certain by waiting
until Postgres reports that the second waits for the first. Made-up data
only.
"""

import threading
from collections.abc import Callable

import pytest
from django.db import connection, transaction

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.audit.access import delete_access_row
from apps.audit.models import AuditEvent
from apps.clubs.models import MemberRole, Organizer, OrganizerMember
from apps.clubs.self_service import remove_member
from apps.clubs.tests.factories import OrganizerMemberFactory, verified_organizer
from apps.clubs.tests.locks import WAIT_SECONDS, wait_until_blocked_by_this_connection
from apps.partners.approval import unsuspend_application
from apps.partners.models import PartnerApplication
from apps.partners.registration import Conflict
from apps.partners.secrets import rotate_client_secret
from apps.partners.tests.factories import approve, reviewable_application, reviewer
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture(autouse=True)
def _no_audit_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    """The audit table refuses the teardown's flush once it has a row."""
    monkeypatch.setattr(AuditEvent.objects, "create", lambda **values: None)


def _owned() -> tuple[PartnerApplication, Organizer, User, User]:
    organizer = verified_organizer()
    owner, other = (UserFactory.create(mfa=True) for _ in range(2))
    for account in (owner, other):
        PlayerFactory.create(account=account)
    application = approve(reviewable_application(organizer=organizer, user=owner))
    OrganizerMemberFactory.create(
        organizer=organizer, account=other, role=MemberRole.ADMIN, mfa=False
    )
    return application, organizer, owner, other


def _run_in_turn(first: Callable[[], object], second: Callable[[], object]) -> object:
    """Run ``first``, then ``second`` on another connection, and commit
    ``first`` once ``second`` waits for it. Returns what ``second`` raised."""
    raised: list[object] = []

    def run() -> None:
        try:
            second()
            raised.append(None)
        except Conflict as error:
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
        if thread.ident is not None:
            thread.join(timeout=WAIT_SECONDS)
    [result] = raised
    return result


@pytest.mark.parametrize("by_staff", [False, True])
def test_a_removal_that_waited_for_an_unsuspension_suspends_again(
    by_staff: bool,
) -> None:
    application, organizer, owner, other = _owned()
    PartnerApplication.objects.filter(pk=application.pk).update(
        suspended_at=application.approved_at
    )
    moderator = reviewer()
    member = OrganizerMember.objects.get(organizer=organizer, account=owner)
    code = owner.player.public_code

    def removal() -> None:
        if by_staff:
            delete_access_row(member, actor=None)
        else:
            remove_member(organizer.pk, code, actor=other)

    raised = _run_in_turn(
        lambda: unsuspend_application(application, actor=moderator, reason="Made up."),
        second=removal,
    )

    assert raised is None
    stored = PartnerApplication.objects.get(pk=application.pk)
    assert stored.suspended_at is not None
    assert not stored.is_approved


def test_a_rotation_that_waited_for_the_removal_is_refused() -> None:
    application, organizer, owner, other = _owned()
    code = owner.player.public_code
    secret = PartnerApplication.objects.get(pk=application.pk).client_secret

    raised = _run_in_turn(
        lambda: remove_member(organizer.pk, code, actor=other),
        second=lambda: rotate_client_secret(
            actor=owner, client_id=application.client_id
        ),
    )

    assert isinstance(raised, Conflict)
    assert raised.code == "not_organizer_admin"
    assert PartnerApplication.objects.get(pk=application.pk).client_secret == secret
