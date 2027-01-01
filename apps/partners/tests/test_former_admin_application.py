"""An application is suspended when its owner stops being an admin of the
Organizer that owns it (ADR 0185).

Every way an admin role ends suspends the application in the same
transaction, as a moderator's suspension does: its tokens end, its pending
first approvals and Link Consents go, and one Audit Event says why. While
the owner is not an admin, it cannot rotate the secret, end the previous
one, or change the card origins. Made-up data only.
"""

import json
from collections.abc import Callable
from typing import Any

import pytest
from django.test import Client
from django.utils import timezone

from apps.accounts.deletion import delete_account
from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.audit.access import delete_access_row, save_access_row
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs.models import MemberRole, Organizer, OrganizerMember
from apps.clubs.self_service import change_member_role, remove_member
from apps.clubs.tests.factories import (
    OrganizerFactory,
    OrganizerMemberFactory,
    verified_organizer,
    verify_login_address,
)
from apps.partners.models import LinkConsent, PartnerApplication
from apps.partners.tests.factories import (
    LINKING_SECRET,
    approve,
    reviewable_application,
)
from apps.partners.tests.linking_flow import basic_auth
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

MATCHES = "/api/v1/partner/matches"
MINE = "/api/v1/me/partner-applications"


def _admin(organizer: Organizer) -> User:
    account: User = UserFactory.create(mfa=True)
    PlayerFactory.create(account=account)
    OrganizerMemberFactory.create(
        organizer=organizer, account=account, role=MemberRole.ADMIN, mfa=False
    )
    return account


def _owned() -> tuple[PartnerApplication, User, User]:
    """An approved application, its owner, and another admin of the
    Organizer that owns it."""
    organizer = verified_organizer()
    owner: User = UserFactory.create(mfa=True)
    PlayerFactory.create(account=owner)
    application = approve(
        reviewable_application(
            organizer=organizer, user=owner, client_secret=LINKING_SECRET
        )
    )
    return application, owner, _admin(organizer)


def _token(application: PartnerApplication) -> Any:
    return Client().post(
        "/oauth/token/",
        {"grant_type": "client_credentials", "scope": "matches:read matches:write"},
        headers={"Authorization": basic_auth(application.client_id, LINKING_SECRET)},
    )


def _membership(application: PartnerApplication) -> OrganizerMember:
    assert application.organizer_id is not None
    assert application.user_id is not None
    return OrganizerMember.objects.get(
        organizer_id=application.organizer_id, account_id=application.user_id
    )


def _removed(application: PartnerApplication, owner: User, other: User) -> User:
    assert application.organizer_id is not None
    remove_member(application.organizer_id, owner.player.public_code, actor=other)
    return other


def _left(application: PartnerApplication, owner: User, other: User) -> User:
    assert application.organizer_id is not None
    remove_member(application.organizer_id, owner.player.public_code, actor=owner)
    return owner


def _demoted(application: PartnerApplication, owner: User, other: User) -> User:
    assert application.organizer_id is not None
    change_member_role(
        application.organizer_id,
        owner.player.public_code,
        actor=other,
        role=MemberRole.MATCH_MANAGER,
    )
    return other


def _staff_deleted(application: PartnerApplication, owner: User, other: User) -> User:
    staff: User = UserFactory.create(is_staff=True, is_superuser=True)
    delete_access_row(_membership(application), actor=staff)
    return staff


def _staff_demoted(application: PartnerApplication, owner: User, other: User) -> User:
    staff: User = UserFactory.create(is_staff=True, is_superuser=True)
    member = _membership(application)
    member.role = MemberRole.MATCH_MANAGER
    save_access_row(member, actor=staff)
    return staff


def _moved_account(application: PartnerApplication, owner: User, other: User) -> User:
    staff: User = UserFactory.create(is_staff=True, is_superuser=True)
    member = _membership(application)
    member.account = verify_login_address(UserFactory.create())
    save_access_row(member, actor=staff)
    return staff


def _moved_organizer(application: PartnerApplication, owner: User, other: User) -> User:
    staff: User = UserFactory.create(is_staff=True, is_superuser=True)
    member = _membership(application)
    member.organizer = OrganizerFactory.create()
    save_access_row(member, actor=staff)
    return staff


def _account_deleted(application: PartnerApplication, owner: User, other: User) -> None:
    delete_account(owner, actor=owner)


Way = Callable[[PartnerApplication, User, User], User | None]
WAYS: list[Way] = [
    _removed,
    _left,
    _demoted,
    _staff_deleted,
    _staff_demoted,
    _moved_account,
    _moved_organizer,
    _account_deleted,
]


@pytest.mark.parametrize("way", WAYS, ids=lambda way: way.__name__.strip("_"))
def test_an_application_is_suspended_when_its_owner_stops_being_an_admin(
    way: Way,
) -> None:
    application, owner, other = _owned()
    LinkConsent.objects.create(
        account=UserFactory.create(),
        application=application,
        scope="profile:read",
        first_granted_at=timezone.now(),
        granted_at=timezone.now(),
    )
    issued = _token(application)
    assert issued.status_code == 200
    bearer = {"Authorization": f"Bearer {issued.json()['access_token']}"}
    assert Client().get(MATCHES, headers=bearer).status_code == 200

    actor = way(application, owner, other)

    stored = PartnerApplication.objects.get(pk=application.pk)
    assert stored.suspended_at is not None
    assert stored.approved_at is not None
    assert not stored.is_approved
    assert Client().get(MATCHES, headers=bearer).status_code == 401
    assert _token(application).status_code == 400
    assert not LinkConsent.objects.exists()
    [event] = AuditEvent.objects.filter(action=AuditAction.OAUTH_APP_SUSPEND)
    assert event.target_object_id == str(application.pk)
    assert event.actor_user_id == (None if actor is None else actor.pk)
    assert event.reason
    assert event.before is not None
    assert event.after is not None
    assert event.before["suspended_at"] is None
    assert event.after["suspended_at"] is not None
    assert event.after["credentials_ended"] == 1


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("post", "client-secret", None),
        ("delete", "previous-client-secret", None),
        ("put", "card-origins", {"card_origins": ["https://made-up.example.com"]}),
    ],
)
def test_an_owner_who_is_not_an_admin_cannot_change_the_application(
    method: str, path: str, body: object
) -> None:
    application, owner, _ = _owned()
    OrganizerMember.objects.filter(account=owner).update(role=MemberRole.MATCH_MANAGER)
    before = PartnerApplication.objects.filter(pk=application.pk).values().get()
    client = Client()
    client.force_login(owner)
    kwargs: dict[str, Any] = {}
    if body is not None:
        kwargs = {"data": json.dumps(body), "content_type": "application/json"}

    answer = getattr(client, method)(f"{MINE}/{application.client_id}/{path}", **kwargs)

    assert answer.status_code == 409
    assert answer.json()["code"] == "not_organizer_admin"
    after = PartnerApplication.objects.filter(pk=application.pk).values().get()
    assert after == before
    assert not AuditEvent.objects.filter(
        target_object_id=str(application.pk), action__startswith="oauth_app."
    ).exists()
