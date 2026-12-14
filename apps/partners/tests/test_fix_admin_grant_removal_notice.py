"""A staff removal of a Club Application Grant tells the Club's admins (#556).

The admin's delete page and its delete action each record one Audit
Event per grant and send one security notice to each admin of the Club,
as the Club's own removal does. The staff Account that removed the grant
gets none, also when it is an admin of the Club. Made-up data only.
"""

from typing import TYPE_CHECKING, Any

import pytest
from django.test import Client
from django.urls import reverse

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs.emails import SECURITY_NOTICE
from apps.clubs.models import Club
from apps.clubs.tests.factories import ClubFactory, ClubRoleFactory
from apps.emails.models import QueuedEmail
from apps.partners.models import ClubApplicationGrant
from apps.partners.tests.factories import ClubApplicationGrantFactory

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse as Response

pytestmark = pytest.mark.django_db


@pytest.fixture
def staff() -> User:
    account: User = UserFactory.create(is_staff=True, is_superuser=True)
    return account


def _club_admin(club: Club) -> User:
    account: User = UserFactory.create()
    ClubRoleFactory.create(club=club, account=account)
    return account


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


def _removals() -> list[tuple[str, Any, Any]]:
    events = AuditEvent.objects.filter(
        action=AuditAction.CLUB_APPLICATION_GRANT_REMOVE
    ).order_by("id")
    return [
        (event.target_object_id, event.before, event.actor_user) for event in events
    ]


def _notices() -> list[str]:
    rows = QueuedEmail.objects.filter(template=SECURITY_NOTICE)
    for row in rows:
        assert "no longer allows a partner application" in " ".join(row.body.split())
    return sorted(row.to for row in rows)


def test_deleting_one_grant_tells_each_other_admin_once(
    staff: User, django_capture_on_commit_callbacks: Any
) -> None:
    club = ClubFactory.create()
    admins = [_club_admin(club), _club_admin(club)]
    ClubRoleFactory.create(club=club, account=staff)
    _club_admin(ClubFactory.create())
    grant = ClubApplicationGrantFactory.create(club=club)
    removed = (str(grant.pk), grant.audit_values(), staff)

    response = _post(
        django_capture_on_commit_callbacks,
        staff,
        reverse("admin:partners_clubapplicationgrant_delete", args=[grant.pk]),
        {"post": "yes"},
    )

    assert response.status_code == 302
    assert not ClubApplicationGrant.objects.exists()
    assert _removals() == [removed]
    assert _notices() == sorted(admin.email for admin in admins)


def test_the_delete_action_tells_each_other_admin_once(
    staff: User, django_capture_on_commit_callbacks: Any
) -> None:
    grants = [ClubApplicationGrantFactory.create() for _ in range(2)]
    admins = [_club_admin(grant.club) for grant in grants for _ in range(2)]
    ClubRoleFactory.create(club=grants[0].club, account=staff)
    kept = ClubApplicationGrantFactory.create()
    _club_admin(kept.club)
    removed = [(str(grant.pk), grant.audit_values(), staff) for grant in grants]

    response = _post(
        django_capture_on_commit_callbacks,
        staff,
        reverse("admin:partners_clubapplicationgrant_changelist"),
        {
            "action": "delete_selected",
            "_selected_action": [str(grant.pk) for grant in grants],
            "post": "yes",
        },
    )

    assert response.status_code == 302
    assert list(ClubApplicationGrant.objects.all()) == [kept]
    assert _removals() == removed
    assert _notices() == sorted(admin.email for admin in admins)
