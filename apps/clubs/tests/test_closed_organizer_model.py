"""What a closed Organizer refuses at the model (#889).

``Organizer.closed_at`` is set once, by ``self_service.close_organizer``.
A closed Organizer cannot be verified (the database refuses it), renamed,
even by an instance loaded before the close, or given a member or a Club
Organizer Grant. The Event and Partner Application rules are tested in
their own apps. Made-up data only.
"""

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, connection, transaction
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditEvent
from apps.clubs.club_self_service import grant_organizer
from apps.clubs.models import (
    CLOSED_ORGANIZER_MESSAGE,
    REMOVED_ORGANIZER_NAME,
    ClubOrganizerGrant,
    ClubRoleKind,
    EvidenceLevel,
    MemberRole,
    Organizer,
    OrganizerMember,
    hold_open_organizer,
)
from apps.clubs.self_service import NotFound
from apps.clubs.services import VerificationEvidenceRefused, verify_organizer
from apps.clubs.tests.factories import (
    ClubFactory,
    ClubOrganizerGrantFactory,
    ClubRoleFactory,
    OrganizerFactory,
    closed_organizer,
    verification_request,
)

pytestmark = pytest.mark.django_db


def _close_stored(organizer: Organizer) -> None:
    """Close the stored row, leaving ``organizer`` as it was loaded."""
    Organizer.objects.filter(pk=organizer.pk).update(
        name=REMOVED_ORGANIZER_NAME, closed_at=timezone.now()
    )


def test_a_new_organizer_is_open() -> None:
    organizer = OrganizerFactory.create()

    assert organizer.closed_at is None
    assert organizer.is_closed is False
    assert closed_organizer().is_closed is True


def test_a_new_organizer_cannot_start_closed() -> None:
    organizer = Organizer(name="Made-up Ladder", closed_at=timezone.now())

    with pytest.raises(ValueError, match="starts open"):
        organizer.save()

    assert not Organizer.objects.exists()


def test_the_database_refuses_a_closed_verified_organizer() -> None:
    organizer = closed_organizer()

    with pytest.raises(IntegrityError), transaction.atomic():
        Organizer.objects.filter(pk=organizer.pk).update(
            verified_at=timezone.now(), verified_by=UserFactory.create()
        )


@pytest.mark.parametrize("update_fields", [None, ["name"], ["name", "listed"]])
def test_an_instance_loaded_before_the_close_cannot_write_its_name_back(
    update_fields: list[str] | None,
) -> None:
    organizer = OrganizerFactory.create(name="Made-up Ladder")
    _close_stored(organizer)

    with pytest.raises(ValidationError) as caught:
        organizer.save(update_fields=update_fields)

    assert caught.value.message_dict == {"name": [CLOSED_ORGANIZER_MESSAGE]}
    organizer.refresh_from_db()
    assert organizer.name == REMOVED_ORGANIZER_NAME
    assert organizer.is_closed


def test_a_full_save_never_reopens_an_organizer() -> None:
    organizer = OrganizerFactory.create()
    Organizer.objects.filter(pk=organizer.pk).update(closed_at=timezone.now())
    # Without the name, the save itself goes through.
    stale = Organizer.objects.defer("name").get(pk=organizer.pk)
    stale.closed_at = None

    stale.save()

    organizer.refresh_from_db()
    assert organizer.is_closed


def test_an_open_organizer_can_still_be_renamed() -> None:
    organizer = OrganizerFactory.create()
    organizer.name = "Made-up New Name"

    organizer.save()

    organizer.refresh_from_db()
    assert organizer.name == "Made-up New Name"


def test_hold_open_organizer_is_true_only_for_an_open_one() -> None:
    organizer = OrganizerFactory.create()
    closed = closed_organizer()

    assert hold_open_organizer(organizer.pk) is True
    assert hold_open_organizer(closed.pk) is False
    assert hold_open_organizer(organizer.pk + closed.pk) is False


def test_a_closed_organizer_gets_no_member() -> None:
    member = OrganizerMember(
        organizer=closed_organizer(),
        account=UserFactory.create(),
        role=MemberRole.MATCH_MANAGER,
    )

    for refused in (member.clean, member.save):
        with pytest.raises(ValidationError) as caught:
            refused()
        assert caught.value.message_dict == {"organizer": [CLOSED_ORGANIZER_MESSAGE]}

    assert not OrganizerMember.objects.exists()


def test_a_closed_organizer_gets_no_club_grant() -> None:
    grant = ClubOrganizerGrant(club=ClubFactory.create(), organizer=closed_organizer())

    for refused in (grant.clean, grant.save):
        with pytest.raises(ValidationError) as caught:
            refused()
        assert caught.value.message_dict == {"organizer": [CLOSED_ORGANIZER_MESSAGE]}

    assert not ClubOrganizerGrant.objects.exists()


def test_a_club_grant_cannot_move_to_a_closed_organizer() -> None:
    grant = ClubOrganizerGrantFactory.create()
    before = grant.organizer_id
    grant.organizer = closed_organizer()

    with pytest.raises(ValidationError):
        grant.save()

    grant.refresh_from_db()
    assert grant.organizer_id == before


def test_an_unchanged_club_grant_never_locks_its_organizer() -> None:
    """The close locks the Organizer, then its grants, so a save that holds
    a grant row must not then wait for the Organizer."""
    grant = ClubOrganizerGrantFactory.create()

    with CaptureQueriesContext(connection) as queries:
        grant.save()

    assert not [q["sql"] for q in queries if "KEY SHARE" in q["sql"]]


def test_a_club_admin_cannot_grant_a_closed_organizer() -> None:
    role = ClubRoleFactory.create(role=ClubRoleKind.ADMIN, account__mfa=True)
    organizer = closed_organizer()

    with pytest.raises(NotFound):
        grant_organizer(role.club_id, organizer.public_code, actor=role.account)

    assert not ClubOrganizerGrant.objects.exists()


def test_staff_cannot_verify_a_closed_organizer() -> None:
    """Even one with an open request, which a close never leaves."""
    request = verification_request()
    organizer = request.organizer
    _close_stored(organizer)
    events = AuditEvent.objects.count()

    with pytest.raises(VerificationEvidenceRefused, match=CLOSED_ORGANIZER_MESSAGE):
        verify_organizer(
            organizer,
            actor=UserFactory.create(is_staff=True, is_superuser=True),
            evidence_level=EvidenceLevel.BASIC,
        )

    organizer.refresh_from_db()
    assert not organizer.is_verified
    assert AuditEvent.objects.count() == events
