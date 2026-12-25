"""Account deletion and the public Organizer listing (#539, ADR 0048).

An Organizer left with no admin member by the deletion leaves the public
listing (the owner's decision on #539, 2026-12-10), the only-member case
included. One that keeps another admin stays listed. Made-up data only.
"""

import pytest
from django.contrib.contenttypes.models import ContentType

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
            target_content_type=ContentType.objects.get_for_model(Organizer),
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


def test_an_organizer_with_another_admin_stays_listed() -> None:
    organizer, account = _listed_organizer_with_admin()
    OrganizerMemberFactory.create(organizer=organizer, role=MemberRole.ADMIN, mfa=False)

    delete_account(account, actor=account)

    assert Organizer.objects.get(pk=organizer.pk).listed is True
    assert list(listed_organizers()) == [organizer]
    assert _listing_events(organizer) == []


def test_the_sole_admins_deletion_clears_it_while_a_match_manager_remains() -> None:
    organizer, account = _listed_organizer_with_admin()
    OrganizerMemberFactory.create(
        organizer=organizer, role=MemberRole.MATCH_MANAGER, mfa=False
    )

    delete_account(account, actor=account)

    stored = Organizer.objects.get(pk=organizer.pk)
    assert stored.listed is False
    # Not the only member, so the name stays (ADR 0048).
    assert stored.name == organizer.name
    assert list(listed_organizers()) == []
    [event] = _listing_events(organizer)
    assert (event.before, event.after) == ({"listed": True}, {"listed": False})
    assert event.actor_user_id is None


def test_a_match_managers_deletion_keeps_it_listed() -> None:
    organizer, _admin = _listed_organizer_with_admin()
    manager: User = UserFactory.create()
    OrganizerMemberFactory.create(
        organizer=organizer, account=manager, role=MemberRole.MATCH_MANAGER, mfa=False
    )

    delete_account(manager, actor=manager)

    assert Organizer.objects.get(pk=organizer.pk).listed is True
    assert _listing_events(organizer) == []


def test_an_unlisted_organizer_records_no_listing_event() -> None:
    organizer, account = _listed_organizer_with_admin()
    Organizer.objects.filter(pk=organizer.pk).update(listed=False)

    delete_account(account, actor=account)

    assert _listing_events(organizer) == []
