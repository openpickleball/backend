"""An unverify takes the Organizer off the public listing (#539, ADR 0124).

The owner's decision of 2026-12-10: an unverify that changes the status
turns ``listed`` off, with one ``organizer.change`` event besides the
unverify event, so after a new verification an adult admin opts in
again. Made-up data only.
"""

import pytest
from allauth.account.models import EmailAddress
from django.contrib.contenttypes.models import ContentType
from django.test import Client

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory, enroll_totp
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs.models import MemberRole, Organizer, listed_organizers
from apps.clubs.self_service import set_listing
from apps.clubs.services import unverify_organizer
from apps.clubs.tests.factories import (
    OrganizerMemberFactory,
    verified_organizer,
    verify,
)
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db


def _adult_admin(organizer: Organizer) -> User:
    account: User = UserFactory.create()
    EmailAddress.objects.create(
        user=account, email=account.email, verified=True, primary=True
    )
    enroll_totp(account)
    PlayerFactory.create(account=account)
    OrganizerMemberFactory.create(
        organizer=organizer, account=account, role=MemberRole.ADMIN
    )
    return account


def _moderator() -> User:
    account: User = UserFactory.create(is_staff=True, is_superuser=True)
    return account


def _listing_events(organizer: Organizer) -> list[AuditEvent]:
    return [
        event
        for event in AuditEvent.objects.filter(
            action=AuditAction.ORGANIZER_CHANGE,
            target_content_type=ContentType.objects.get_for_model(Organizer),
            target_object_id=str(organizer.pk),
        ).order_by("pk")
        if "listed" in (event.after or {})
    ]


def test_unverifying_a_listed_organizer_unlists_it_with_one_event() -> None:
    organizer = verified_organizer()
    admin = _adult_admin(organizer)
    set_listing(organizer.pk, actor=admin, listed=True)
    moderator = _moderator()

    unverify_organizer(organizer, actor=moderator, reason="Made-up reason")

    assert Organizer.objects.get(pk=organizer.pk).listed is False
    events = _listing_events(organizer)
    assert len(events) == 2
    last = events[-1]
    assert (last.before, last.after) == ({"listed": True}, {"listed": False})
    assert last.actor_user_id == moderator.pk
    [unverify] = AuditEvent.objects.filter(
        action=AuditAction.ORGANIZER_UNVERIFY,
        target_content_type=ContentType.objects.get_for_model(Organizer),
        target_object_id=str(organizer.pk),
    )
    assert "listed" not in (unverify.after or {})


def test_unverifying_an_unlisted_organizer_records_no_change_event() -> None:
    organizer = verified_organizer()

    unverify_organizer(organizer, actor=_moderator())

    assert _listing_events(organizer) == []
    assert not AuditEvent.objects.filter(
        action=AuditAction.ORGANIZER_CHANGE,
        target_content_type=ContentType.objects.get_for_model(Organizer),
        target_object_id=str(organizer.pk),
    ).exists()


def test_a_repeated_unverify_records_nothing_more() -> None:
    organizer = verified_organizer()
    admin = _adult_admin(organizer)
    set_listing(organizer.pk, actor=admin, listed=True)
    moderator = _moderator()
    unverify_organizer(organizer, actor=moderator)

    unverify_organizer(Organizer.objects.get(pk=organizer.pk), actor=moderator)

    assert len(_listing_events(organizer)) == 2


def test_verified_again_it_stays_off_until_an_admin_opts_in() -> None:
    organizer = verified_organizer()
    admin = _adult_admin(organizer)
    set_listing(organizer.pk, actor=admin, listed=True)
    unverify_organizer(organizer, actor=_moderator())

    verify(Organizer.objects.get(pk=organizer.pk))

    assert Organizer.objects.get(pk=organizer.pk).listed is False
    assert list(listed_organizers()) == []
    assert Client().get("/api/v1/organizers/listing").json() == []

    set_listing(organizer.pk, actor=admin, listed=True)

    assert list(listed_organizers()) == [organizer]
