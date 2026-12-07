"""A moderator who owns an application an Organizer granted may still
unverify it (#231, ADR 0118).

An Organizer admin grants any approved application by its client_id,
without its owner's consent, so refusing an unverify by that owner
would let an admin keep a chosen moderator from unverifying. The owner
refusal applies only to verify. Made-up data only.
"""

import pytest
from django.contrib.auth.models import Permission

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs.services import (
    NotAllowedToVerify,
    unverify_organizer,
    verify_organizer,
)
from apps.clubs.tests.factories import qualify_for_verify, verified_organizer
from apps.partners.tests.factories import (
    OrganizerApplicationGrantFactory,
    PartnerApplicationFactory,
)

pytestmark = pytest.mark.django_db


def _moderator() -> User:
    account: User = UserFactory.create()
    account.user_permissions.add(
        Permission.objects.get(
            content_type__app_label="clubs", codename="verify_organizer"
        )
    )
    return account


def test_unverify_by_the_owner_of_a_granted_application_succeeds() -> None:
    organizer = verified_organizer()
    moderator = _moderator()
    OrganizerApplicationGrantFactory.create(
        organizer=organizer,
        application=PartnerApplicationFactory.create(user=moderator),
    )

    unverify_organizer(organizer, actor=moderator, reason="Made-up reason.")

    organizer.refresh_from_db()
    assert not organizer.is_verified
    events = AuditEvent.objects.filter(action=AuditAction.ORGANIZER_UNVERIFY)
    assert [event.actor_user for event in events] == [moderator]


def test_verify_by_the_owner_of_a_granted_application_is_still_refused() -> None:
    organizer = verified_organizer()
    moderator = _moderator()
    OrganizerApplicationGrantFactory.create(
        organizer=organizer,
        application=PartnerApplicationFactory.create(user=moderator),
    )
    unverify_organizer(organizer, actor=_moderator(), reason="Made-up reason.")
    qualify_for_verify(organizer)

    with pytest.raises(NotAllowedToVerify):
        verify_organizer(organizer, actor=moderator, evidence_level="basic")

    organizer.refresh_from_db()
    assert not organizer.is_verified
