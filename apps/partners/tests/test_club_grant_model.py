"""Club Application Grants: the row, its audit, and its notices (#556).

A Club lets one Partner Application name it on direct matches. Each add,
change, and removal records one Audit Event with the Club's OPEN Code
and the application's client id, never a name or an email, and tells the
Club's other admins. Made-up data only.
"""

import json
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

import pytest
from django.db import IntegrityError, transaction
from django.test import Client
from django.urls import reverse

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.audit.access import delete_access_row, save_access_row
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs.emails import SECURITY_NOTICE
from apps.clubs.models import Club
from apps.clubs.tests.factories import ClubFactory, ClubRoleFactory
from apps.emails.models import QueuedEmail
from apps.partners.models import ClubApplicationGrant
from apps.partners.tests.factories import (
    ClubApplicationGrantFactory,
    PartnerApplicationFactory,
)

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

pytestmark = pytest.mark.django_db

GRANT_ACTIONS = [
    AuditAction.CLUB_APPLICATION_GRANT_ADD,
    AuditAction.CLUB_APPLICATION_GRANT_CHANGE,
    AuditAction.CLUB_APPLICATION_GRANT_REMOVE,
]


@pytest.fixture
def superuser() -> "_User":
    account: _User = UserFactory.create(is_staff=True, is_superuser=True)
    return account


@pytest.fixture
def admin_client(client: Client, superuser: "_User") -> Client:
    client.force_login(superuser)
    return client


def _events() -> list[AuditEvent]:
    return list(AuditEvent.objects.filter(action__in=GRANT_ACTIONS).order_by("id"))


def _club_admin(club: Club) -> User:
    account: User = UserFactory.create()
    ClubRoleFactory.create(club=club, account=account)
    return account


def _bodies(capture: Any, change: Callable[[], object]) -> dict[str, list[str]]:
    """Run ``change`` and its on_commit callbacks, and give the security
    notices by recipient. Nothing is queued before the commit."""
    with capture(execute=False) as callbacks:
        change()
    assert not QueuedEmail.objects.filter(template=SECURITY_NOTICE).exists()
    for callback in callbacks:
        callback()
    bodies: dict[str, list[str]] = {}
    for row in QueuedEmail.objects.filter(template=SECURITY_NOTICE).order_by("pk"):
        bodies.setdefault(row.to, []).append(row.body)
    return bodies


# The row.


def test_it_shows_codes_only() -> None:
    grant = ClubApplicationGrantFactory.create()

    assert str(grant) == f"{grant.club.public_code} {grant.application.client_id}"


def test_a_club_grants_an_application_once() -> None:
    grant = ClubApplicationGrantFactory.create()

    with transaction.atomic(), pytest.raises(IntegrityError, match="unique_pair"):
        ClubApplicationGrant.objects.create(
            club=grant.club, application=grant.application
        )


# The audit.


def test_the_admin_records_one_event_per_add_change_and_delete(
    admin_client: Client, superuser: "_User"
) -> None:
    club = ClubFactory.create()
    application = PartnerApplicationFactory.create()
    other = PartnerApplicationFactory.create()

    added = admin_client.post(
        reverse("admin:partners_clubapplicationgrant_add"),
        {"club": str(club.pk), "application": str(application.pk)},
    )
    assert added.status_code == 302
    grant = ClubApplicationGrant.objects.get()
    changed = admin_client.post(
        reverse("admin:partners_clubapplicationgrant_change", args=[grant.pk]),
        {"club": str(club.pk), "application": str(other.pk)},
    )
    assert changed.status_code == 302
    deleted = admin_client.post(
        reverse("admin:partners_clubapplicationgrant_delete", args=[grant.pk]),
        {"post": "yes"},
    )

    assert deleted.status_code == 302
    first = {"club": club.public_code, "application": application.client_id}
    second = {"club": club.public_code, "application": other.client_id}
    events = _events()
    assert [(e.action, e.before, e.after) for e in events] == [
        (AuditAction.CLUB_APPLICATION_GRANT_ADD, None, first),
        (AuditAction.CLUB_APPLICATION_GRANT_CHANGE, first, second),
        (AuditAction.CLUB_APPLICATION_GRANT_REMOVE, second, None),
    ]
    assert {e.actor_user for e in events} == {superuser}
    stored = json.dumps([[e.before, e.after] for e in events])
    for value in (club.name, application.name, other.name):
        assert value not in stored


@pytest.mark.parametrize("parent", ["clubs_club", "partners_partnerapplication"])
def test_deleting_the_club_or_the_application_records_the_removal(
    admin_client: Client, superuser: "_User", parent: str
) -> None:
    grant = ClubApplicationGrantFactory.create()
    values = grant.audit_values()
    pk = grant.club_id if parent == "clubs_club" else grant.application_id

    response = admin_client.post(
        reverse(f"admin:{parent}_delete", args=[pk]), {"post": "yes"}
    )

    assert response.status_code == 302
    assert not ClubApplicationGrant.objects.exists()
    [event] = _events()
    assert event.action == AuditAction.CLUB_APPLICATION_GRANT_REMOVE
    assert event.target_object_id == str(grant.pk)
    assert (event.before, event.after) == (values, None)
    assert event.actor_user == superuser


# The notices.


def test_an_add_and_a_removal_tell_the_other_admins_by_code(
    django_capture_on_commit_callbacks: Any,
) -> None:
    club = ClubFactory.create()
    actor, other = _club_admin(club), _club_admin(club)
    inactive = _club_admin(club)
    inactive.is_active = False
    inactive.save(update_fields=["is_active"])
    _club_admin(ClubFactory.create())
    grant = ClubApplicationGrant(
        club=club, application=PartnerApplicationFactory.create()
    )

    added = _bodies(
        django_capture_on_commit_callbacks, lambda: save_access_row(grant, actor=actor)
    )
    QueuedEmail.objects.all().delete()
    removed = _bodies(
        django_capture_on_commit_callbacks,
        lambda: delete_access_row(grant, actor=actor),
    )

    for bodies, sentence in (
        (added, "now allows a partner application to name it"),
        (removed, "no longer allows a partner application to name it"),
    ):
        assert list(bodies) == [other.email]
        [body] = bodies[other.email]
        text = " ".join(body.split())
        assert f"Club {club.public_code} {sentence}" in text
        for value in (grant.application.client_id, grant.application.name, club.name):
            assert value not in body


def test_moving_a_grant_tells_both_clubs(
    django_capture_on_commit_callbacks: Any,
) -> None:
    grant = ClubApplicationGrantFactory.create()
    old_admin = _club_admin(grant.club)
    new_club = ClubFactory.create()
    new_admin = _club_admin(new_club)
    staff = UserFactory.create(is_staff=True, is_superuser=True)
    grant.club = new_club

    bodies = _bodies(
        django_capture_on_commit_callbacks, lambda: save_access_row(grant, actor=staff)
    )

    [old] = bodies[old_admin.email]
    [new] = bodies[new_admin.email]
    assert "no longer allows" in " ".join(old.split())
    assert "now allows" in " ".join(new.split())
