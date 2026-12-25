"""A staff removal of an Organizer Application Grant or a Club Organizer
Grant in the admin tells the admins it protects (#653).

The grant admins' delete page and delete action each record one Audit
Event per grant and send one security notice to each other admin of the
Organizer (an Organizer Application Grant) or the Club (a Club Organizer
Grant), as the self-service removal does. The staff Account that removed
the grant gets none, also when it is one of those admins. Deleting an
Organizer, a Club, or a Partner Application still records the grants it
cascades to and sends no notice. Made-up data only.
"""

from typing import TYPE_CHECKING, Any

import pytest
from django.test import Client
from django.urls import reverse

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs.emails import SECURITY_NOTICE
from apps.clubs.models import Club, ClubOrganizerGrant, MemberRole, Organizer
from apps.clubs.tests.factories import (
    ClubOrganizerGrantFactory,
    ClubRoleFactory,
    OrganizerMemberFactory,
)
from apps.emails.models import QueuedEmail
from apps.partners.models import OrganizerApplicationGrant
from apps.partners.tests.factories import OrganizerApplicationGrantFactory

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse as Response

pytestmark = pytest.mark.django_db

ORGANIZER_GRANT_REMOVED = "no longer has permission to act for organizer"
CLUB_GRANT_REMOVED = "no longer allows organizer"


@pytest.fixture
def staff() -> User:
    account: User = UserFactory.create(is_staff=True, is_superuser=True)
    return account


def _organizer_admin(organizer: Organizer, account: User | None = None) -> User:
    member = OrganizerMemberFactory.create(
        organizer=organizer,
        account=account or UserFactory.create(),
        role=MemberRole.ADMIN,
    )
    admin: User = member.account
    return admin


def _club_admin(club: Club, account: User | None = None) -> User:
    role = ClubRoleFactory.create(club=club, account=account or UserFactory.create())
    admin: User = role.account
    return admin


def _post(capture: Any, staff: User, url: str, data: dict[str, Any]) -> "Response":
    """Post as ``staff``, then run the on_commit callbacks. The notices
    stay queued: no callback runs the task that sends one."""
    client = Client()
    client.force_login(staff)
    with capture(execute=False) as callbacks:
        response = client.post(url, data)
    for callback in callbacks:
        callback()
    return response


def _removals(action: AuditAction) -> list[tuple[str, Any, Any]]:
    events = AuditEvent.objects.filter(action=action).order_by("id")
    return [
        (event.target_object_id, event.before, event.actor_user) for event in events
    ]


def _notices(sentence: str) -> list[str]:
    rows = QueuedEmail.objects.filter(template=SECURITY_NOTICE)
    for row in rows:
        assert sentence in " ".join(row.body.split())
    return sorted(row.to for row in rows)


def test_deleting_one_organizer_application_grant_tells_each_other_admin(
    staff: User, django_capture_on_commit_callbacks: Any
) -> None:
    grant = OrganizerApplicationGrantFactory.create()
    admins = [_organizer_admin(grant.organizer) for _ in range(2)]
    _organizer_admin(grant.organizer, staff)
    removed = (str(grant.pk), grant.audit_values(), staff)

    response = _post(
        django_capture_on_commit_callbacks,
        staff,
        reverse("admin:partners_organizerapplicationgrant_delete", args=[grant.pk]),
        {"post": "yes"},
    )

    assert response.status_code == 302
    assert not OrganizerApplicationGrant.objects.exists()
    assert _removals(AuditAction.ORGANIZER_APPLICATION_GRANT_REMOVE) == [removed]
    assert _notices(ORGANIZER_GRANT_REMOVED) == sorted(a.email for a in admins)


def test_the_organizer_application_grant_delete_action_tells_each_other_admin(
    staff: User, django_capture_on_commit_callbacks: Any
) -> None:
    grants = [OrganizerApplicationGrantFactory.create() for _ in range(2)]
    admins = [_organizer_admin(g.organizer) for g in grants for _ in range(2)]
    _organizer_admin(grants[0].organizer, staff)
    kept = OrganizerApplicationGrantFactory.create()
    _organizer_admin(kept.organizer)
    removed = [(str(g.pk), g.audit_values(), staff) for g in grants]

    response = _post(
        django_capture_on_commit_callbacks,
        staff,
        reverse("admin:partners_organizerapplicationgrant_changelist"),
        {
            "action": "delete_selected",
            "_selected_action": [str(g.pk) for g in grants],
            "post": "yes",
        },
    )

    assert response.status_code == 302
    assert list(OrganizerApplicationGrant.objects.all()) == [kept]
    assert _removals(AuditAction.ORGANIZER_APPLICATION_GRANT_REMOVE) == removed
    assert _notices(ORGANIZER_GRANT_REMOVED) == sorted(a.email for a in admins)


def test_deleting_one_club_organizer_grant_tells_each_other_club_admin(
    staff: User, django_capture_on_commit_callbacks: Any
) -> None:
    grant = ClubOrganizerGrantFactory.create()
    admins = [_club_admin(grant.club) for _ in range(2)]
    _club_admin(grant.club, staff)
    _organizer_admin(grant.organizer)
    removed = (str(grant.pk), grant.audit_values(), staff)

    response = _post(
        django_capture_on_commit_callbacks,
        staff,
        reverse("admin:clubs_cluborganizergrant_delete", args=[grant.pk]),
        {"post": "yes"},
    )

    assert response.status_code == 302
    assert not ClubOrganizerGrant.objects.exists()
    assert _removals(AuditAction.CLUB_ORGANIZER_GRANT_REMOVE) == [removed]
    assert _notices(CLUB_GRANT_REMOVED) == sorted(a.email for a in admins)


def test_the_club_organizer_grant_delete_action_tells_each_other_club_admin(
    staff: User, django_capture_on_commit_callbacks: Any
) -> None:
    grants = [ClubOrganizerGrantFactory.create() for _ in range(2)]
    admins = [_club_admin(g.club) for g in grants for _ in range(2)]
    _club_admin(grants[0].club, staff)
    kept = ClubOrganizerGrantFactory.create()
    _club_admin(kept.club)
    removed = [(str(g.pk), g.audit_values(), staff) for g in grants]

    response = _post(
        django_capture_on_commit_callbacks,
        staff,
        reverse("admin:clubs_cluborganizergrant_changelist"),
        {
            "action": "delete_selected",
            "_selected_action": [str(g.pk) for g in grants],
            "post": "yes",
        },
    )

    assert response.status_code == 302
    assert list(ClubOrganizerGrant.objects.all()) == [kept]
    assert _removals(AuditAction.CLUB_ORGANIZER_GRANT_REMOVE) == removed
    assert _notices(CLUB_GRANT_REMOVED) == sorted(a.email for a in admins)
