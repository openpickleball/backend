"""Deleting a grant's parent in the admin sends no security notice (#653).

An Organizer, a Club, or a Partner Application deleted from its admin
records a removal for each grant the delete cascades to, with the staff
Account as actor, and queues no security notice: the parent is going.
Made-up data only.
"""

from typing import Any

import pytest
from django.test import Client
from django.urls import reverse

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs.emails import SECURITY_NOTICE
from apps.clubs.models import ClubOrganizerGrant, MemberRole
from apps.clubs.tests.factories import (
    ClubOrganizerGrantFactory,
    ClubRoleFactory,
    OrganizerMemberFactory,
)
from apps.emails.models import QueuedEmail
from apps.partners.models import ClubApplicationGrant, OrganizerApplicationGrant
from apps.partners.tests.factories import (
    ClubApplicationGrantFactory,
    OrganizerApplicationGrantFactory,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def staff() -> User:
    account: User = UserFactory.create(is_staff=True, is_superuser=True)
    return account


def _post(capture: Any, staff: User, url: str, data: dict[str, Any]) -> int:
    """Post as ``staff``, run the on_commit callbacks, return the status."""
    client = Client()
    client.force_login(staff)
    with capture(execute=False) as callbacks:
        response = client.post(url, data)
    for callback in callbacks:
        callback()
    status: int = response.status_code
    return status


def _removed(action: AuditAction) -> list[tuple[str, Any]]:
    events = AuditEvent.objects.filter(action=action).order_by("id")
    return [(event.target_object_id, event.actor_user) for event in events]


def test_deleting_an_organizer_records_its_grants_and_sends_nothing(
    staff: User, django_capture_on_commit_callbacks: Any
) -> None:
    app_grant = OrganizerApplicationGrantFactory.create()
    organizer = app_grant.organizer
    club_grant = ClubOrganizerGrantFactory.create(organizer=organizer)
    OrganizerMemberFactory.create(organizer=organizer, role=MemberRole.ADMIN)
    ClubRoleFactory.create(club=club_grant.club)

    status = _post(
        django_capture_on_commit_callbacks,
        staff,
        reverse("admin:clubs_organizer_delete", args=[organizer.pk]),
        {"post": "yes"},
    )

    assert status == 302
    assert not OrganizerApplicationGrant.objects.exists()
    assert not ClubOrganizerGrant.objects.exists()
    assert _removed(AuditAction.ORGANIZER_APPLICATION_GRANT_REMOVE) == [
        (str(app_grant.pk), staff)
    ]
    assert _removed(AuditAction.CLUB_ORGANIZER_GRANT_REMOVE) == [
        (str(club_grant.pk), staff)
    ]
    assert not QueuedEmail.objects.filter(template=SECURITY_NOTICE).exists()


def test_the_club_delete_action_records_its_grants_and_sends_nothing(
    staff: User, django_capture_on_commit_callbacks: Any
) -> None:
    club_grant = ClubOrganizerGrantFactory.create()
    club = club_grant.club
    app_grant = ClubApplicationGrantFactory.create(club=club)
    ClubRoleFactory.create(club=club)
    OrganizerMemberFactory.create(organizer=club_grant.organizer, role=MemberRole.ADMIN)

    status = _post(
        django_capture_on_commit_callbacks,
        staff,
        reverse("admin:clubs_club_changelist"),
        {
            "action": "delete_selected",
            "_selected_action": [str(club.pk)],
            "post": "yes",
        },
    )

    assert status == 302
    assert not ClubOrganizerGrant.objects.exists()
    assert not ClubApplicationGrant.objects.exists()
    assert _removed(AuditAction.CLUB_ORGANIZER_GRANT_REMOVE) == [
        (str(club_grant.pk), staff)
    ]
    assert _removed(AuditAction.CLUB_APPLICATION_GRANT_REMOVE) == [
        (str(app_grant.pk), staff)
    ]
    assert not QueuedEmail.objects.filter(template=SECURITY_NOTICE).exists()


def test_deleting_an_application_records_its_grants_and_sends_nothing(
    staff: User, django_capture_on_commit_callbacks: Any
) -> None:
    org_grant = OrganizerApplicationGrantFactory.create()
    application = org_grant.application
    club_grant = ClubApplicationGrantFactory.create(application=application)
    OrganizerMemberFactory.create(organizer=org_grant.organizer, role=MemberRole.ADMIN)
    ClubRoleFactory.create(club=club_grant.club)

    status = _post(
        django_capture_on_commit_callbacks,
        staff,
        reverse("admin:partners_partnerapplication_delete", args=[application.pk]),
        {"post": "yes"},
    )

    assert status == 302
    assert not OrganizerApplicationGrant.objects.exists()
    assert not ClubApplicationGrant.objects.exists()
    assert _removed(AuditAction.ORGANIZER_APPLICATION_GRANT_REMOVE) == [
        (str(org_grant.pk), staff)
    ]
    assert _removed(AuditAction.CLUB_APPLICATION_GRANT_REMOVE) == [
        (str(club_grant.pk), staff)
    ]
    assert not QueuedEmail.objects.filter(template=SECURITY_NOTICE).exists()
