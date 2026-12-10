"""Account deletion and the public Organizer listing (#539, ADR 0048).

An Organizer whose only member deletes their Account is that person: it
leaves the public listing with its name. An Organizer with other members
stays listed. Made-up data only.
"""

import pytest

from apps.accounts.deletion import delete_account
from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs.models import MemberRole, Organizer, listed_organizers
from apps.clubs.tests.factories import OrganizerMemberFactory, verified_organizer

pytestmark = pytest.mark.django_db


def _listed_organizer_with_admin() -> tuple[Organizer, User]:
    organizer = verified_organizer()
    account: User = UserFactory.create()
    OrganizerMemberFactory.create(
        organizer=organizer, account=account, role=MemberRole.ADMIN, mfa=False
    )
    Organizer.objects.filter(pk=organizer.pk).update(listed=True)
    return organizer, account


def _listing_events(organizer: Organizer) -> list[AuditEvent]:
    return [
        event
        for event in AuditEvent.objects.filter(
            action=AuditAction.ORGANIZER_CHANGE,
            target_object_id=str(organizer.pk),
        )
        if "listed" in (event.after or {})
    ]


def test_the_only_members_deletion_clears_the_listing() -> None:
    organizer, account = _listed_organizer_with_admin()

    delete_account(account, actor=account)

    assert Organizer.objects.get(pk=organizer.pk).listed is False
    assert list(listed_organizers()) == []
    [event] = _listing_events(organizer)
    assert (event.before, event.after) == ({"listed": True}, {"listed": False})
    # The deleted Account is never the actor (ADR 0048).
    assert event.actor_user_id is None


def test_a_staff_deletion_records_the_staff_actor() -> None:
    organizer, account = _listed_organizer_with_admin()
    staff = UserFactory.create(is_staff=True)

    delete_account(account, actor=staff)

    [event] = _listing_events(organizer)
    assert event.actor_user_id == staff.pk


def test_an_organizer_with_another_member_stays_listed() -> None:
    organizer, account = _listed_organizer_with_admin()
    OrganizerMemberFactory.create(organizer=organizer, mfa=False)

    delete_account(account, actor=account)

    assert Organizer.objects.get(pk=organizer.pk).listed is True
    assert list(listed_organizers()) == [organizer]
    assert _listing_events(organizer) == []


def test_an_unlisted_organizer_records_no_listing_event() -> None:
    organizer, account = _listed_organizer_with_admin()
    Organizer.objects.filter(pk=organizer.pk).update(listed=False)

    delete_account(account, actor=account)

    assert _listing_events(organizer) == []
