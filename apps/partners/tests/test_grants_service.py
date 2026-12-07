"""Organizer Application Grants through self-service (#231, ADR 0118).

``apps.partners.grants``: an Organizer's members list the applications it
owns and granted, its admins grant an approved application by client_id
and remove a grant, and an application lists the Organizers it acts for.
Made-up data only.
"""

from datetime import timedelta
from typing import Any

import pytest
from django.utils import timezone

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs.models import MemberRole, Organizer
from apps.clubs.self_service import Conflict
from apps.clubs.tests.factories import (
    OrganizerFactory,
    OrganizerMemberFactory,
    verified_organizer,
)
from apps.emails.models import QueuedEmail
from apps.partners import grants
from apps.partners.models import OrganizerApplicationGrant, PartnerApplication
from apps.partners.tests.factories import (
    OrganizerApplicationGrantFactory,
    PartnerApplicationFactory,
    approved_application,
)
from config.conflicts import ConflictCode

pytestmark = pytest.mark.django_db


def _member(organizer: Organizer, role: str = MemberRole.ADMIN, **kwargs: Any) -> User:
    account: User = UserFactory.create()
    OrganizerMemberFactory.create(
        organizer=organizer, account=account, role=role, **kwargs
    )
    return account


def _production(**kwargs: Any) -> PartnerApplication:
    application = approved_application(**kwargs)
    application.is_sandbox = False
    application.save(update_fields=["is_sandbox"])
    return application


@pytest.fixture
def organizer() -> Organizer:
    return verified_organizer()


@pytest.fixture
def admin(organizer: Organizer) -> User:
    return _member(organizer)


# Listing (A1).


@pytest.mark.parametrize("role", [MemberRole.ADMIN, MemberRole.MATCH_MANAGER])
def test_a_member_lists_owned_and_granted_applications(
    organizer: Organizer, role: str
) -> None:
    owned = PartnerApplicationFactory.create(organizer=organizer, client_id="b-owned")
    granted = OrganizerApplicationGrantFactory.create(
        organizer=organizer,
        application=PartnerApplicationFactory.create(client_id="a-granted"),
    )
    OrganizerApplicationGrantFactory.create(
        organizer=organizer,
        application=PartnerApplicationFactory.create(client_id="c-granted"),
    )
    PartnerApplicationFactory.create()  # another platform, not listed

    views = grants.list_organizer_applications(
        organizer.pk, actor=_member(organizer, role)
    )

    assert [(view.application, view.relation) for view in views] == [
        ("b-owned", grants.Relation.OWNER),
        ("a-granted", grants.Relation.GRANT),
        ("c-granted", grants.Relation.GRANT),
    ]
    assert views[0].name == owned.name
    assert views[0].granted_at is None
    assert views[1].name == granted.application.name
    assert views[1].granted_at == granted.created_at


def test_an_owned_and_granted_application_appears_once_per_relation(
    organizer: Organizer,
) -> None:
    application = PartnerApplicationFactory.create(organizer=organizer)
    OrganizerApplicationGrantFactory.create(
        organizer=organizer, application=application
    )

    views = grants.list_organizer_applications(organizer.pk, actor=_member(organizer))

    assert [view.relation for view in views] == [
        grants.Relation.OWNER,
        grants.Relation.GRANT,
    ]


def test_an_unverified_organizers_member_lists_too() -> None:
    organizer = OrganizerFactory.create()
    PartnerApplicationFactory.create(organizer=organizer)

    views = grants.list_organizer_applications(organizer.pk, actor=_member(organizer))

    assert len(views) == 1


@pytest.mark.parametrize(
    "build",
    [
        lambda organizer: UserFactory.create(mfa=True),
        lambda organizer: _member(organizer, mfa=False),
        lambda organizer: _member(
            organizer, hold_ends_at=timezone.now() + timedelta(hours=1)
        ),
        lambda organizer: _inactive(_member(organizer)),
    ],
    ids=["non_member", "no_mfa", "held", "inactive"],
)
def test_anyone_else_is_not_found(organizer: Organizer, build: Any) -> None:
    with pytest.raises(grants.NotFound):
        grants.list_organizer_applications(organizer.pk, actor=build(organizer))


def _inactive(account: User) -> User:
    account.is_active = False
    account.save(update_fields=["is_active"])
    return account


# Granting (A2).


def test_an_admin_grants_an_approved_application(
    organizer: Organizer, admin: User, django_capture_on_commit_callbacks: Any
) -> None:
    other_admin = _member(organizer)
    application = _production()

    with django_capture_on_commit_callbacks(execute=False) as callbacks:
        view = grants.grant_application(
            organizer.pk, application.client_id, actor=admin
        )
    for callback in callbacks:
        callback()

    grant = OrganizerApplicationGrant.objects.get(organizer=organizer)
    assert grant.application == application
    assert view == grants.ApplicationView(
        application=application.client_id,
        name=application.name,
        relation=grants.Relation.GRANT,
        status=grants.ApplicationStatus.ACTIVE,
        granted_at=grant.created_at,
    )
    event = AuditEvent.objects.get(action=AuditAction.ORGANIZER_APPLICATION_GRANT_ADD)
    assert event.actor_user == admin
    assert event.after == {
        "organizer": organizer.public_code,
        "application": application.client_id,
    }
    # The other admins hear of it; the actor does not.
    assert {row.to for row in QueuedEmail.objects.all()} == {other_admin.email}


def _refused(organizer: Organizer, client_id: str, actor: User) -> str:
    with pytest.raises(grants.UnknownApplication) as error:
        grants.grant_application(organizer.pk, client_id, actor=actor)
    assert not OrganizerApplicationGrant.objects.filter(organizer=organizer).exists()
    return str(error.value)


def _suspended() -> PartnerApplication:
    application = _production()
    application.suspended_at = timezone.now()
    application.save(update_fields=["suspended_at"])
    return application


def _sandbox() -> PartnerApplication:
    """Approved, but still marked ``is_sandbox`` (approval clears it)."""
    application = approved_application()
    application.is_sandbox = True
    application.save(update_fields=["is_sandbox"])
    return application


def _revoked() -> PartnerApplication:
    application = PartnerApplicationFactory.create()
    application.revoked_at = timezone.now()
    application.save(update_fields=["revoked_at"])
    return application


@pytest.mark.parametrize(
    "build",
    [
        lambda organizer: "unknown-client-id",
        lambda organizer: PartnerApplicationFactory.create().client_id,
        lambda organizer: _sandbox().client_id,
        lambda organizer: _suspended().client_id,
        lambda organizer: _revoked().client_id,
        lambda organizer: _production(user=organizer.verified_by).client_id,
        lambda organizer: "",
        lambda organizer: "x" * 256,
        lambda organizer: "bad\x00id",
        lambda organizer: "bad\nid",
    ],
    ids=[
        "unknown",
        "unapproved",
        "sandbox",
        "suspended",
        "revoked",
        "verifier_owned",
        "empty",
        "too_long",
        "nul",
        "newline",
    ],
)
def test_every_refused_application_gets_one_fixed_text(
    organizer: Organizer, admin: User, build: Any
) -> None:
    client_id = build(organizer)

    message = _refused(organizer, client_id, admin)

    assert message == grants.UNKNOWN_APPLICATION_MESSAGE
    if client_id:
        assert client_id not in message


def test_a_repeat_grant_is_a_conflict(organizer: Organizer, admin: User) -> None:
    application = _production()
    grants.grant_application(organizer.pk, application.client_id, actor=admin)

    with pytest.raises(Conflict) as error:
        grants.grant_application(organizer.pk, application.client_id, actor=admin)

    assert error.value.code == ConflictCode.ALREADY_GRANTED
    assert str(error.value) == grants.ALREADY_GRANTED_MESSAGE
    assert OrganizerApplicationGrant.objects.filter(organizer=organizer).count() == 1


def test_an_owned_application_is_a_conflict(organizer: Organizer, admin: User) -> None:
    application = _production(organizer=organizer)

    with pytest.raises(Conflict) as error:
        grants.grant_application(organizer.pk, application.client_id, actor=admin)

    assert error.value.code == ConflictCode.ALREADY_GRANTED


@pytest.mark.parametrize(
    "build",
    [
        lambda organizer: _member(organizer, MemberRole.MATCH_MANAGER),
        lambda organizer: UserFactory.create(mfa=True),
        lambda organizer: _member(organizer, mfa=False),
        lambda organizer: _member(
            organizer, hold_ends_at=timezone.now() + timedelta(hours=1)
        ),
    ],
    ids=["match_manager", "non_member", "no_mfa", "held_admin"],
)
def test_only_an_admin_grants(organizer: Organizer, build: Any) -> None:
    application = _production()

    with pytest.raises(grants.NotFound):
        grants.grant_application(
            organizer.pk, application.client_id, actor=build(organizer)
        )

    assert not OrganizerApplicationGrant.objects.exists()


def test_an_unverified_organizer_cannot_grant() -> None:
    organizer = OrganizerFactory.create()
    application = _production()

    with pytest.raises(grants.NotFound):
        grants.grant_application(
            organizer.pk, application.client_id, actor=_member(organizer)
        )


def test_an_unknown_organizer_is_not_found(admin: User) -> None:
    with pytest.raises(grants.NotFound):
        grants.grant_application(0, _production().client_id, actor=admin)


# Removing (A3).


def test_an_admin_removes_a_grant(organizer: Organizer, admin: User) -> None:
    grant = OrganizerApplicationGrantFactory.create(
        organizer=organizer, application=_production()
    )

    grants.remove_grant(organizer.pk, grant.application.client_id, actor=admin)

    assert not OrganizerApplicationGrant.objects.exists()
    event = AuditEvent.objects.get(
        action=AuditAction.ORGANIZER_APPLICATION_GRANT_REMOVE
    )
    assert event.actor_user == admin


def test_an_unverified_organizers_admin_removes_a_grant() -> None:
    organizer = OrganizerFactory.create()
    grant = OrganizerApplicationGrantFactory.create(organizer=organizer)

    grants.remove_grant(
        organizer.pk, grant.application.client_id, actor=_member(organizer)
    )

    assert not OrganizerApplicationGrant.objects.exists()


@pytest.mark.parametrize("client_id", ["unknown", "", "x" * 256, "bad\x00id"])
def test_no_such_grant_is_not_found(
    organizer: Organizer, admin: User, client_id: str
) -> None:
    with pytest.raises(grants.NotFound):
        grants.remove_grant(organizer.pk, client_id, actor=admin)


def test_an_owned_application_has_no_grant_to_remove(
    organizer: Organizer, admin: User
) -> None:
    application = PartnerApplicationFactory.create(organizer=organizer)

    with pytest.raises(grants.NotFound):
        grants.remove_grant(organizer.pk, application.client_id, actor=admin)


def test_another_organizers_grant_is_not_found(
    organizer: Organizer, admin: User
) -> None:
    grant = OrganizerApplicationGrantFactory.create(organizer=OrganizerFactory.create())

    with pytest.raises(grants.NotFound):
        grants.remove_grant(organizer.pk, grant.application.client_id, actor=admin)

    assert OrganizerApplicationGrant.objects.filter(pk=grant.pk).exists()


def test_a_match_manager_cannot_remove(organizer: Organizer) -> None:
    grant = OrganizerApplicationGrantFactory.create(organizer=organizer)

    with pytest.raises(grants.NotFound):
        grants.remove_grant(
            organizer.pk,
            grant.application.client_id,
            actor=_member(organizer, MemberRole.MATCH_MANAGER),
        )

    assert OrganizerApplicationGrant.objects.filter(pk=grant.pk).exists()


# The partner's list (A4).


def test_an_application_lists_the_organizers_it_acts_for() -> None:
    owner = OrganizerFactory.create()
    application = PartnerApplicationFactory.create(organizer=owner)
    granting = verified_organizer()
    grant = OrganizerApplicationGrantFactory.create(
        organizer=granting, application=application
    )
    OrganizerApplicationGrantFactory.create()  # another application's grant

    views = grants.organizers_for_application(application)

    assert views == [
        grants.OrganizerView(
            organizer=owner.public_code,
            relation=grants.Relation.OWNER,
            verified=False,
            granted_at=None,
        ),
        grants.OrganizerView(
            organizer=granting.public_code,
            relation=grants.Relation.GRANT,
            verified=True,
            granted_at=grant.created_at,
        ),
    ]


def test_a_platform_with_no_grant_lists_nothing() -> None:
    assert grants.organizers_for_application(approved_application()) == []
