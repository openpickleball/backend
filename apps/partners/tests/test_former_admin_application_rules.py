"""What a suspension for a former admin leaves alone, who it tells, and how
it is lifted (ADR 0185).

The suspension itself, for each way an admin role ends, is in
``test_former_admin_application``. Made-up data only.
"""

from collections.abc import Callable
from typing import Any

import pytest
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.accounts.deletion import delete_account
from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.audit.access import save_access_row
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs.emails import SECURITY_NOTICE
from apps.clubs.models import MemberRole, Organizer, OrganizerMember
from apps.clubs.self_service import change_member_role, remove_member
from apps.clubs.tests.factories import OrganizerMemberFactory, verified_organizer
from apps.emails.models import QueuedEmail
from apps.emails.tests.hygiene import assert_clean_message
from apps.events.tests.factories import EventFactory
from apps.matches.tests.factories import MatchFactory
from apps.partners import approval
from apps.partners.approval import (
    OWNER_NOT_ORGANIZER_ADMIN,
    ApprovalRefused,
    revoke_application,
    suspend_application,
    unsuspend_application,
)
from apps.partners.models import OrganizerApplicationGrant, PartnerApplication
from apps.partners.registration import Conflict, lock_own_application
from apps.partners.secrets import rotate_client_secret
from apps.partners.tests.factories import (
    approve,
    approved_application,
    reviewable_application,
    reviewer,
)
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

REASON = "Made-up review reason."


def _admin(organizer: Organizer) -> User:
    account: User = UserFactory.create(mfa=True)
    PlayerFactory.create(account=account)
    OrganizerMemberFactory.create(
        organizer=organizer, account=account, role=MemberRole.ADMIN, mfa=False
    )
    return account


def _application(organizer: Organizer, owner: User) -> PartnerApplication:
    return approve(reviewable_application(organizer=organizer, user=owner))


def _owned() -> tuple[PartnerApplication, Organizer, User, User]:
    organizer = verified_organizer()
    owner: User = UserFactory.create(mfa=True)
    PlayerFactory.create(account=owner)
    return _application(organizer, owner), organizer, owner, _admin(organizer)


def _remove(organizer: Organizer, member: User, actor: User) -> None:
    remove_member(organizer.pk, member.player.public_code, actor=actor)


def _suspended(application: PartnerApplication) -> bool:
    stored = PartnerApplication.objects.get(pk=application.pk)
    return stored.suspended_at is not None


def _suspensions() -> list[str]:
    return list(
        AuditEvent.objects.filter(action=AuditAction.OAUTH_APP_SUSPEND)
        .order_by("id")
        .values_list("target_object_id", flat=True)
    )


def test_other_applications_and_stored_matches_stay_as_they_are() -> None:
    application, organizer, owner, other = _owned()
    others = _application(verified_organizer(), other)
    PartnerApplication.objects.filter(pk=others.pk).update(organizer=organizer)
    elsewhere = _application(verified_organizer(), owner)
    platform = approved_application(user=owner)
    granted = approved_application(user=UserFactory.create(mfa=True))
    for grantee in (platform, granted):
        OrganizerApplicationGrant.objects.create(
            organizer=organizer, application=grantee
        )
    match = MatchFactory.create(
        event=EventFactory.create(organizer=organizer),
        submitted_by_user=None,
        submitted_by_application=application,
    )
    before = type(match).objects.filter(pk=match.pk).values().get()

    _remove(organizer, owner, other)

    assert _suspensions() == [str(application.pk)]
    for untouched in (others, elsewhere, platform, granted):
        assert PartnerApplication.objects.get(pk=untouched.pk).is_approved
    assert type(match).objects.filter(pk=match.pk).values().get() == before


def test_an_application_with_no_authority_is_left_as_it_is() -> None:
    application, organizer, owner, other = _owned()
    suspended, revoked, unapproved = (
        PartnerApplication.objects.create(
            name="Made-up App",
            user=owner,
            organizer=organizer,
            client_type=PartnerApplication.CLIENT_CONFIDENTIAL,
            authorization_grant_type=PartnerApplication.GRANT_CLIENT_CREDENTIALS,
        )
        for _ in range(3)
    )
    approve(suspended)
    earlier = timezone.now()
    PartnerApplication.objects.filter(pk=suspended.pk).update(suspended_at=earlier)
    PartnerApplication.objects.filter(pk=revoked.pk).update(revoked_at=earlier)
    untouched = PartnerApplication.objects.filter(
        pk__in=[suspended.pk, revoked.pk, unapproved.pk]
    ).order_by("pk")
    before = list(untouched.values())

    _remove(organizer, owner, other)

    assert _suspended(application)
    assert list(untouched.all().values()) == before
    assert _suspensions() == [str(application.pk)]


def test_a_member_who_was_no_admin_suspends_nothing() -> None:
    application, organizer, owner, other = _owned()
    OrganizerMember.objects.filter(account=owner).update(role=MemberRole.MATCH_MANAGER)

    _remove(organizer, owner, other)

    assert not _suspended(application)


def test_a_change_that_keeps_the_admin_role_suspends_nothing() -> None:
    application, organizer, _owner, _other = _owned()
    member = OrganizerMember.objects.get(organizer=organizer, account=application.user)
    member.hold_ends_at = timezone.now()

    save_access_row(member, actor=None)

    assert not _suspended(application)


def test_a_failed_suspension_fails_the_removal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    application, organizer, owner, other = _owned()

    def fail(application: PartnerApplication) -> int:
        raise RuntimeError("Made-up failure.")

    monkeypatch.setattr(approval, "revoke_tokens", fail)

    with pytest.raises(RuntimeError, match="Made-up failure"):
        _remove(organizer, owner, other)

    assert OrganizerMember.objects.filter(account=owner).exists()
    assert not _suspended(application)
    assert _suspensions() == []


def test_removing_the_owner_in_the_admin_suspends_the_application() -> None:
    application, organizer, owner, _other = _owned()
    staff = UserFactory.create(is_staff=True, is_superuser=True)
    client = Client()
    client.force_login(staff)
    members = list(organizer.members.order_by("pk"))
    data = {
        "name": organizer.name,
        "members-TOTAL_FORMS": str(len(members)),
        "members-INITIAL_FORMS": str(len(members)),
    }
    for index, member in enumerate(members):
        data[f"members-{index}-id"] = str(member.pk)
        data[f"members-{index}-organizer"] = str(organizer.pk)
        data[f"members-{index}-account"] = str(member.account_id)
        data[f"members-{index}-role"] = member.role
        if member.account_id == owner.pk:
            data[f"members-{index}-DELETE"] = "on"

    answer = client.post(
        reverse("admin:clubs_organizer_change", args=[organizer.pk]), data
    )

    assert answer.status_code == 302
    assert not OrganizerMember.objects.filter(account=owner).exists()
    assert _suspended(application)
    event = AuditEvent.objects.get(action=AuditAction.OAUTH_APP_SUSPEND)
    assert event.actor_user == staff


def test_it_is_unsuspended_only_once_the_owner_is_an_admin_again() -> None:
    application, organizer, owner, other = _owned()
    change_member_role(
        organizer.pk,
        owner.player.public_code,
        actor=other,
        role=MemberRole.MATCH_MANAGER,
    )
    moderator = reviewer()

    with pytest.raises(ApprovalRefused) as refused:
        unsuspend_application(application, actor=moderator, reason=REASON)

    assert str(refused.value) == OWNER_NOT_ORGANIZER_ADMIN
    assert _suspended(application)

    OrganizerMember.objects.filter(account=owner).update(role=MemberRole.ADMIN)
    assert unsuspend_application(application, actor=moderator, reason=REASON)
    assert PartnerApplication.objects.get(pk=application.pk).is_approved


def test_the_admin_page_cannot_give_it_another_owner() -> None:
    application, organizer, owner, other = _owned()
    _remove(organizer, owner, other)
    staff = UserFactory.create(is_staff=True, is_superuser=True)
    client = Client()
    client.force_login(staff)

    client.post(
        reverse("admin:partners_partnerapplication_change", args=[application.pk]),
        {"name": application.name, "user": str(other.pk)},
    )

    assert PartnerApplication.objects.get(pk=application.pk).user_id == owner.pk


def test_a_revoked_application_keeps_its_own_answer() -> None:
    application, _organizer, owner, _other = _owned()
    revoke_application(application, actor=reviewer(), reason=REASON)
    OrganizerMember.objects.filter(account=owner).delete()

    with pytest.raises(Conflict) as refused:
        rotate_client_secret(actor=owner, client_id=application.client_id)

    assert refused.value.code == "application_revoked"


def test_an_admin_owner_still_changes_a_suspended_application() -> None:
    application, _organizer, owner, _other = _owned()
    suspend_application(application, actor=reviewer(), reason=REASON)

    assert rotate_client_secret(
        actor=owner, client_id=application.client_id
    ).client_secret
    assert lock_own_application(owner, application.client_id) == application


# The notice.


def _told(capture: Any, change: Callable[[], object]) -> dict[str, list[str]]:
    """The body of each suspension notice, by recipient."""
    with capture(execute=False) as callbacks:
        change()
    for callback in callbacks:
        callback()
    told: dict[str, list[str]] = {}
    for row in QueuedEmail.objects.filter(
        template=SECURITY_NOTICE, body__contains="was suspended"
    ).order_by("pk"):
        told.setdefault(row.to, []).append(row.body)
    return told


def test_every_admin_and_the_former_one_are_told(
    django_capture_on_commit_callbacks: Any,
) -> None:
    application, organizer, owner, other = _owned()
    third = _admin(organizer)

    told = _told(
        django_capture_on_commit_callbacks,
        lambda: _remove(organizer, owner, other),
    )

    assert set(told) == {owner.email, other.email, third.email}
    for recipient, bodies in told.items():
        [body] = bodies
        assert organizer.public_code in body
        assert "no longer an admin" in body
        assert "register a new one" in " ".join(body.split())
        hidden = [
            application.client_id,
            application.name,
            organizer.name,
            *(a.email for a in (owner, other, third)),
            *(a.player.display_name for a in (owner, other, third)),
        ]
        assert not [value for value in hidden if value in body], recipient


def test_an_admin_who_leaves_is_not_told(
    django_capture_on_commit_callbacks: Any,
) -> None:
    _, organizer, owner, other = _owned()

    told = _told(
        django_capture_on_commit_callbacks,
        lambda: _remove(organizer, owner, owner),
    )

    assert set(told) == {other.email}


def test_a_deleted_account_is_not_told(
    django_capture_on_commit_callbacks: Any,
) -> None:
    _, _, owner, other = _owned()
    address = owner.email

    told = _told(
        django_capture_on_commit_callbacks,
        lambda: delete_account(owner, actor=owner),
    )

    assert set(told) == {other.email}
    assert address not in told


def test_each_suspended_application_has_its_own_notice(
    django_capture_on_commit_callbacks: Any,
) -> None:
    _, organizer, owner, other = _owned()
    second = approved_application(user=owner)
    PartnerApplication.objects.filter(pk=second.pk).update(organizer=organizer)

    told = _told(
        django_capture_on_commit_callbacks,
        lambda: _remove(organizer, owner, other),
    )

    assert len(told[other.email]) == 2
    assert len(_suspensions()) == 2


def test_the_notice_passes_the_email_rules() -> None:
    from apps.clubs.emails import render_security_notice
    from apps.clubs.notices import ORGANIZER, NoticeKind, SecurityNotice

    organizer = verified_organizer()
    notice = SecurityNotice(
        kind=NoticeKind.APPLICATION_SUSPENDED,
        scope=ORGANIZER,
        scope_id=organizer.pk,
        code=organizer.public_code,
    )

    assert_clean_message(
        render_security_notice(
            "made.up@example.com",
            scope=notice.scope,
            code=notice.code,
            summary=notice.summary(),
            follow_up=notice.follow_up(),
        )
    )
