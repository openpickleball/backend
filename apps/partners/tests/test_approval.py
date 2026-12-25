"""The moderator approval service for Partner Applications (issue #29).

Approve (two moderators for a platform), reject, suspend, unsuspend,
revoke, and set the Scope Set, each with its actor rules, its state
checks, and at most one Audit Event. Made-up data only.
"""

import secrets
from datetime import timedelta
from typing import TYPE_CHECKING, Any

import pytest
from django.contrib.auth.models import Permission
from django.contrib.contenttypes.models import ContentType
from django.utils import timezone
from oauth2_provider.models import (
    get_access_token_model,
    get_grant_model,
    get_id_token_model,
    get_refresh_token_model,
)

from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs.tests.factories import (
    OrganizerFactory,
    OrganizerMemberFactory,
    verified_organizer,
)
from apps.partners.approval import (
    REVIEW_PERMISSION,
    WIDER_THAN_REQUESTED,
    ApprovalOutcome,
    ApprovalRefused,
    NotAllowedToReview,
    approval_problem,
    approve_application,
    is_platform,
    reject_application,
    revoke_application,
    revoke_tokens,
    set_scope_set,
    suspend_application,
    unsuspend_application,
)
from apps.partners.models import PartnerApplication
from apps.partners.scopes import ScopeSet
from apps.partners.tests.factories import (
    PartnerApplicationFactory,
    open_request,
    reviewable_application,
    reviewer,
)

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

pytestmark = pytest.mark.django_db

REASON = "Made-up review reason."
AccessToken = get_access_token_model()
RefreshToken = get_refresh_token_model()
Grant = get_grant_model()
IDToken = get_id_token_model()


@pytest.fixture
def moderator() -> "_User":
    return reviewer()


@pytest.fixture
def second() -> "_User":
    return reviewer()


@pytest.fixture
def owned() -> PartnerApplication:
    """An Organizer-owned application that meets the approval rules."""
    return reviewable_application(organizer=verified_organizer())


@pytest.fixture
def platform() -> PartnerApplication:
    return reviewable_application()


def _events(application: PartnerApplication, action: str | None = None) -> list[Any]:
    events = AuditEvent.objects.filter(
        target_content_type=ContentType.objects.get_for_model(PartnerApplication),
        target_object_id=str(application.pk),
    )
    if action is not None:
        events = events.filter(action=action)
    return list(events.order_by("pk"))


def _stored(application: PartnerApplication) -> PartnerApplication:
    return PartnerApplication.objects.get(pk=application.pk)


def _approved(
    application: PartnerApplication,
    moderator: "_User",
    scope_set: ScopeSet = ScopeSet.SUBMITTER,
) -> PartnerApplication:
    """Approved through the service: one moderator, or two for a platform."""
    approve_application(
        application, actor=moderator, scope_set=scope_set, reason=REASON
    )
    if is_platform(application):
        approve_application(
            application, actor=reviewer(), scope_set=scope_set, reason=REASON
        )
    return _stored(application)


def _tokens(application: PartnerApplication) -> dict[str, Any]:
    """One access token with a refresh token, a grant, and an ID token."""
    owner = application.user or UserFactory.create()
    later = timezone.now() + timedelta(hours=1)
    id_token = IDToken.objects.create(
        application=application, user=owner, expires=later
    )
    access = AccessToken.objects.create(
        application=application,
        user=owner,
        token="",
        token_checksum=secrets.token_hex(32),
        expires=later,
        scope="ratings:read",
        id_token=id_token,
    )
    refresh = RefreshToken.objects.create(
        application=application,
        user=owner,
        token="",
        token_checksum=secrets.token_hex(32),
        access_token=access,
    )
    grant = Grant.objects.create(
        application=application,
        user=owner,
        code=secrets.token_hex(16),
        expires=later,
        redirect_uri="https://partner.example.com/callback",
    )
    return {"access": access, "refresh": refresh, "grant": grant, "id": id_token}


# Approval, one step for an Organizer-owned application.


def test_an_organizer_owned_application_is_approved_in_one_step(
    owned: PartnerApplication, moderator: "_User"
) -> None:
    outcome = approve_application(
        owned, actor=moderator, scope_set=ScopeSet.READ_ONLY, reason=REASON
    )

    assert outcome == ApprovalOutcome.APPROVED
    stored = _stored(owned)
    assert stored.approved_at is not None
    assert stored.approved_by_id == moderator.pk
    assert stored.scope_set == ScopeSet.READ_ONLY
    assert stored.is_sandbox is False
    assert stored.is_approved
    (event,) = _events(owned)
    assert event.action == AuditAction.OAUTH_APP_APPROVE
    assert event.actor_user_id == moderator.pk
    assert event.reason == REASON
    assert event.after["stage"] == "single"
    assert event.after["scope_set"] == ScopeSet.READ_ONLY
    assert event.before["approved_at"] is None


def test_the_event_holds_no_identifying_value(
    owned: PartnerApplication, moderator: "_User"
) -> None:
    approve_application(
        owned, actor=moderator, scope_set=ScopeSet.SUBMITTER, reason=REASON
    )

    (event,) = _events(owned)
    text = f"{event.before} {event.after}"
    assert owned.name not in text
    assert owned.security_contact_email not in text
    assert owned.user is not None
    assert owned.user.email not in text
    assert set(event.after) == {
        "approved_at",
        "approved_by",
        "scope_set",
        "is_sandbox",
        "first_approved_at",
        "first_approved_by",
        "first_approved_scope_set",
        "suspended_at",
        "revoked_at",
        "production_requested_at",
        "stage",
    }


def test_the_given_instance_is_updated(
    owned: PartnerApplication, moderator: "_User"
) -> None:
    approve_application(
        owned, actor=moderator, scope_set=ScopeSet.SUBMITTER, reason=REASON
    )

    assert owned.is_approved
    assert owned.scope_set == ScopeSet.SUBMITTER


# Who may review.


def test_an_account_without_the_permission_is_refused(
    owned: PartnerApplication,
) -> None:
    account = UserFactory.create(mfa=True, is_staff=True)

    with pytest.raises(NotAllowedToReview):
        approve_application(
            owned, actor=account, scope_set=ScopeSet.SUBMITTER, reason=REASON
        )

    assert _stored(owned).approved_at is None
    assert _events(owned) == []


def test_a_reviewer_without_mfa_is_refused(owned: PartnerApplication) -> None:
    account = UserFactory.create(mfa=False)
    account.user_permissions.add(
        Permission.objects.get(codename="review_partnerapplication")
    )

    with pytest.raises(NotAllowedToReview):
        approve_application(
            owned, actor=account, scope_set=ScopeSet.SUBMITTER, reason=REASON
        )

    assert _events(owned) == []


def test_an_inactive_reviewer_is_refused(
    owned: PartnerApplication, moderator: "_User"
) -> None:
    type(moderator).objects.filter(pk=moderator.pk).update(is_active=False)

    with pytest.raises(NotAllowedToReview):
        approve_application(
            owned, actor=moderator, scope_set=ScopeSet.SUBMITTER, reason=REASON
        )

    assert _stored(owned).approved_at is None


def test_a_permission_removed_after_loading_counts(
    owned: PartnerApplication, moderator: "_User"
) -> None:
    assert moderator.has_perm(REVIEW_PERMISSION)
    moderator.user_permissions.clear()

    with pytest.raises(NotAllowedToReview):
        approve_application(
            owned, actor=moderator, scope_set=ScopeSet.SUBMITTER, reason=REASON
        )


def test_an_anonymous_actor_is_refused(owned: PartnerApplication) -> None:
    from django.contrib.auth.models import AnonymousUser

    with pytest.raises(NotAllowedToReview):
        approve_application(
            owned,
            actor=AnonymousUser(),
            scope_set=ScopeSet.SUBMITTER,
            reason=REASON,
        )


def test_the_owner_cannot_review_their_own_application() -> None:
    owner = reviewer()
    application = reviewable_application(organizer=verified_organizer(), user=owner)

    with pytest.raises(NotAllowedToReview):
        approve_application(
            application, actor=owner, scope_set=ScopeSet.SUBMITTER, reason=REASON
        )

    assert _events(application) == []


@pytest.mark.parametrize("role", ["admin", "match_manager"])
def test_a_member_of_the_owning_organizer_cannot_review(
    owned: PartnerApplication, moderator: "_User", role: str
) -> None:
    OrganizerMemberFactory.create(
        organizer=owned.organizer, account=moderator, role=role
    )

    with pytest.raises(NotAllowedToReview):
        approve_application(
            owned, actor=moderator, scope_set=ScopeSet.SUBMITTER, reason=REASON
        )

    assert _stored(owned).approved_at is None
    assert _events(owned) == []


@pytest.mark.parametrize(
    "call",
    [
        lambda app, actor: reject_application(app, actor=actor, reason=REASON),
        lambda app, actor: suspend_application(app, actor=actor, reason=REASON),
        lambda app, actor: unsuspend_application(app, actor=actor, reason=REASON),
        lambda app, actor: revoke_application(app, actor=actor, reason=REASON),
        lambda app, actor: set_scope_set(
            app, actor=actor, scope_set=ScopeSet.READ_ONLY, reason=REASON
        ),
    ],
)
def test_the_conflict_rule_applies_to_every_action(
    owned: PartnerApplication, moderator: "_User", call: Any
) -> None:
    approved = _approved(owned, reviewer())
    OrganizerMemberFactory.create(organizer=approved.organizer, account=moderator)

    with pytest.raises(NotAllowedToReview):
        call(approved, moderator)


@pytest.mark.parametrize("reason", ["", "   ", "x" * 1001])
def test_a_blank_or_long_reason_is_refused(
    owned: PartnerApplication, moderator: "_User", reason: str
) -> None:
    with pytest.raises(ValueError, match="reason"):
        approve_application(
            owned, actor=moderator, scope_set=ScopeSet.SUBMITTER, reason=reason
        )

    assert _events(owned) == []


@pytest.mark.parametrize("scope_set", ["", "everything", None, ScopeSet.NONE])
def test_an_unknown_scope_set_is_refused(
    owned: PartnerApplication, moderator: "_User", scope_set: Any
) -> None:
    with pytest.raises(ValueError, match="Scope Set"):
        approve_application(owned, actor=moderator, scope_set=scope_set, reason=REASON)

    assert _stored(owned).approved_at is None


# The approval rules.


def _refused(application: PartnerApplication, moderator: "_User") -> str:
    with pytest.raises(ApprovalRefused) as refused:
        approve_application(
            application, actor=moderator, scope_set=ScopeSet.SUBMITTER, reason=REASON
        )
    assert _stored(application).approved_at is None
    assert _stored(application).first_approved_at is None
    assert _events(application) == []
    return str(refused.value)


def test_an_unverified_owning_organizer_is_refused(moderator: "_User") -> None:
    application = reviewable_application(organizer=OrganizerFactory.create())

    assert "organizer" in _refused(application, moderator)


def test_an_http_redirect_uri_is_refused(moderator: "_User") -> None:
    application = reviewable_application(
        organizer=verified_organizer(),
        redirect_uris="https://partner.example.com/a http://partner.example.com/b",
    )

    message = _refused(application, moderator)
    assert "https" in message
    assert "partner.example.com" not in message


def test_no_redirect_uri_is_accepted(moderator: "_User") -> None:
    application = reviewable_application(
        organizer=verified_organizer(), redirect_uris=""
    )

    assert approval_problem(application, ScopeSet.SUBMITTER) is None


def test_a_missing_security_contact_is_refused(moderator: "_User") -> None:
    application = reviewable_application(
        organizer=verified_organizer(), security_contact_email=""
    )

    assert "security contact" in _refused(application, moderator)


def test_unaccepted_sharing_rules_are_refused(moderator: "_User") -> None:
    application = reviewable_application(
        organizer=verified_organizer(), sharing_rules_accepted_at=None
    )

    assert "sharing rules" in _refused(application, moderator)


def test_no_requested_scope_set_is_refused(moderator: "_User") -> None:
    application = reviewable_application(
        organizer=verified_organizer(), requested_scope_set=ScopeSet.NONE
    )

    assert "requested" in _refused(application, moderator)


def test_a_wider_scope_set_than_requested_is_refused(moderator: "_User") -> None:
    application = reviewable_application(
        ScopeSet.READ_ONLY, organizer=verified_organizer()
    )

    assert _refused(application, moderator) == WIDER_THAN_REQUESTED


def test_a_narrower_scope_set_than_requested_is_granted(
    owned: PartnerApplication, moderator: "_User"
) -> None:
    approve_application(
        owned, actor=moderator, scope_set=ScopeSet.READ_ONLY, reason=REASON
    )

    assert _stored(owned).scope_set == ScopeSet.READ_ONLY


def test_no_owner_is_refused(moderator: "_User") -> None:
    application = reviewable_application(organizer=verified_organizer(), user=None)

    assert "owner" in _refused(application, moderator)


def test_an_owner_without_mfa_is_refused(moderator: "_User") -> None:
    application = reviewable_application(
        organizer=verified_organizer(), user=UserFactory.create(mfa=False)
    )

    assert "owner" in _refused(application, moderator)


def test_an_inactive_owner_is_refused(moderator: "_User") -> None:
    owner = UserFactory.create(mfa=True)
    application = reviewable_application(organizer=verified_organizer(), user=owner)
    type(owner).objects.filter(pk=owner.pk).update(is_active=False)

    assert "owner" in _refused(application, moderator)


def test_approval_problem_is_none_for_a_reviewable_application(
    owned: PartnerApplication,
) -> None:
    assert approval_problem(owned, ScopeSet.SUBMITTER) is None
    assert approval_problem(owned, owned.requested_scope_set) is None


def test_approval_problem_writes_nothing(moderator: "_User") -> None:
    application = reviewable_application(security_contact_email="")

    assert approval_problem(application, ScopeSet.SUBMITTER) is not None
    assert _events(application) == []


# Two moderators for a platform.


def test_a_platform_first_approval_writes_only_the_first_approval(
    platform: PartnerApplication, moderator: "_User"
) -> None:
    outcome = approve_application(
        platform, actor=moderator, scope_set=ScopeSet.SUBMITTER, reason=REASON
    )

    assert outcome == ApprovalOutcome.FIRST_RECORDED
    stored = _stored(platform)
    assert stored.approved_at is None
    assert stored.scope_set == ScopeSet.NONE
    assert stored.is_sandbox is True
    assert stored.first_approved_at is not None
    assert stored.first_approved_by_id == moderator.pk
    assert stored.first_approved_scope_set == ScopeSet.SUBMITTER
    assert not stored.is_approved
    (event,) = _events(platform)
    assert event.action == AuditAction.OAUTH_APP_APPROVE
    assert event.after["stage"] == "first"


def test_the_same_moderator_cannot_approve_a_platform_twice(
    platform: PartnerApplication, moderator: "_User"
) -> None:
    approve_application(
        platform, actor=moderator, scope_set=ScopeSet.SUBMITTER, reason=REASON
    )

    with pytest.raises(NotAllowedToReview):
        approve_application(
            platform, actor=moderator, scope_set=ScopeSet.SUBMITTER, reason=REASON
        )

    assert _stored(platform).approved_at is None
    assert len(_events(platform)) == 1


def test_a_second_moderator_completes_a_platform_approval(
    platform: PartnerApplication, moderator: "_User", second: "_User"
) -> None:
    approve_application(
        platform, actor=moderator, scope_set=ScopeSet.SUBMITTER, reason=REASON
    )

    outcome = approve_application(
        platform, actor=second, scope_set=ScopeSet.SUBMITTER, reason=REASON
    )

    assert outcome == ApprovalOutcome.APPROVED
    stored = _stored(platform)
    assert stored.is_approved
    assert stored.approved_by_id == second.pk
    assert stored.scope_set == ScopeSet.SUBMITTER
    assert stored.is_sandbox is False
    assert stored.first_approved_at is None
    assert stored.first_approved_by_id is None
    assert stored.first_approved_scope_set == ScopeSet.NONE
    _first, final = _events(platform)
    assert final.after["stage"] == "final"
    assert final.actor_user_id == second.pk


def test_a_second_moderator_must_name_the_same_scope_set(
    platform: PartnerApplication, moderator: "_User", second: "_User"
) -> None:
    approve_application(
        platform, actor=moderator, scope_set=ScopeSet.SUBMITTER, reason=REASON
    )

    with pytest.raises(ApprovalRefused):
        approve_application(
            platform, actor=second, scope_set=ScopeSet.READ_ONLY, reason=REASON
        )

    stored = _stored(platform)
    assert stored.approved_at is None
    assert stored.first_approved_by_id == moderator.pk
    assert len(_events(platform)) == 1


def test_the_second_approval_checks_the_rules_again(
    platform: PartnerApplication, moderator: "_User", second: "_User"
) -> None:
    approve_application(
        platform, actor=moderator, scope_set=ScopeSet.SUBMITTER, reason=REASON
    )
    PartnerApplication.objects.filter(pk=platform.pk).update(security_contact_email="")

    with pytest.raises(ApprovalRefused):
        approve_application(
            platform, actor=second, scope_set=ScopeSet.SUBMITTER, reason=REASON
        )

    assert _stored(platform).approved_at is None


# Approving an approved application only widens it.


def test_approving_the_same_set_again_records_nothing(
    owned: PartnerApplication, moderator: "_User"
) -> None:
    approved = _approved(owned, moderator)

    outcome = approve_application(
        approved, actor=reviewer(), scope_set=ScopeSet.SUBMITTER, reason=REASON
    )

    assert outcome == ApprovalOutcome.UNCHANGED
    assert len(_events(owned)) == 1


def test_approval_cannot_narrow(owned: PartnerApplication, moderator: "_User") -> None:
    approved = _approved(owned, moderator)

    with pytest.raises(ApprovalRefused, match="set Scope Set"):
        approve_application(
            approved, actor=reviewer(), scope_set=ScopeSet.READ_ONLY, reason=REASON
        )

    assert _stored(owned).scope_set == ScopeSet.SUBMITTER


def test_widening_an_organizer_owned_application(
    owned: PartnerApplication, moderator: "_User"
) -> None:
    approved = _approved(owned, moderator, ScopeSet.READ_ONLY)
    # A widening needs an open production access request (#430).
    open_request(approved)

    outcome = approve_application(
        approved, actor=reviewer(), scope_set=ScopeSet.SUBMITTER, reason=REASON
    )

    assert outcome == ApprovalOutcome.APPROVED
    assert _stored(owned).scope_set == ScopeSet.SUBMITTER
    assert _events(owned)[-1].after["stage"] == "single"


def test_widening_a_platform_needs_two_moderators(
    platform: PartnerApplication, moderator: "_User", second: "_User"
) -> None:
    approved = _approved(platform, reviewer(), ScopeSet.READ_ONLY)
    # A widening needs an open production access request (#430).
    open_request(approved)

    first = approve_application(
        approved, actor=moderator, scope_set=ScopeSet.SUBMITTER, reason=REASON
    )

    assert first == ApprovalOutcome.FIRST_RECORDED
    stored = _stored(platform)
    # It keeps its current set meanwhile.
    assert stored.scope_set == ScopeSet.READ_ONLY
    assert stored.is_approved
    assert stored.first_approved_scope_set == ScopeSet.SUBMITTER

    final = approve_application(
        approved, actor=second, scope_set=ScopeSet.SUBMITTER, reason=REASON
    )

    assert final == ApprovalOutcome.APPROVED
    stored = _stored(platform)
    assert stored.scope_set == ScopeSet.SUBMITTER
    assert stored.first_approved_at is None


def test_widening_beyond_the_requested_set_is_refused(moderator: "_User") -> None:
    application = reviewable_application(
        ScopeSet.READ_ONLY, organizer=verified_organizer()
    )
    approved = _approved(application, moderator, ScopeSet.READ_ONLY)

    with pytest.raises(ApprovalRefused, match=WIDER_THAN_REQUESTED):
        approve_application(
            approved, actor=reviewer(), scope_set=ScopeSet.SUBMITTER, reason=REASON
        )


# Reject.


def test_reject_records_the_reason(
    owned: PartnerApplication, moderator: "_User"
) -> None:
    assert reject_application(owned, actor=moderator, reason=REASON) is True

    (event,) = _events(owned)
    assert event.action == AuditAction.OAUTH_APP_REJECT
    assert event.reason == REASON
    assert _stored(owned).approved_at is None


def test_reject_clears_a_pending_first_approval(
    platform: PartnerApplication, moderator: "_User", second: "_User"
) -> None:
    approve_application(
        platform, actor=moderator, scope_set=ScopeSet.SUBMITTER, reason=REASON
    )

    reject_application(platform, actor=second, reason=REASON)

    stored = _stored(platform)
    assert stored.first_approved_at is None
    assert stored.first_approved_by_id is None
    assert stored.first_approved_scope_set == ScopeSet.NONE
    assert _events(platform)[-1].action == AuditAction.OAUTH_APP_REJECT


def test_reject_of_a_pending_widening_keeps_the_approval(
    platform: PartnerApplication, moderator: "_User", second: "_User"
) -> None:
    approved = _approved(platform, reviewer(), ScopeSet.READ_ONLY)
    # A widening needs an open production access request (#430).
    open_request(approved)
    approve_application(
        approved, actor=moderator, scope_set=ScopeSet.SUBMITTER, reason=REASON
    )

    reject_application(approved, actor=second, reason=REASON)

    stored = _stored(platform)
    assert stored.is_approved
    assert stored.scope_set == ScopeSet.READ_ONLY
    assert stored.first_approved_at is None


def test_reject_of_an_approved_application_is_refused(
    owned: PartnerApplication, moderator: "_User"
) -> None:
    approved = _approved(owned, moderator)

    with pytest.raises(ApprovalRefused, match="suspend or revoke"):
        reject_application(approved, actor=reviewer(), reason=REASON)

    assert _stored(owned).is_approved


def test_reject_needs_a_reason(owned: PartnerApplication, moderator: "_User") -> None:
    with pytest.raises(ValueError, match="reason"):
        reject_application(owned, actor=moderator, reason="")


# Suspend and unsuspend.


def test_suspend_ends_every_token(
    owned: PartnerApplication, moderator: "_User"
) -> None:
    approved = _approved(owned, moderator)
    tokens = _tokens(approved)
    other = _tokens(
        _approved(reviewable_application(organizer=verified_organizer()), moderator)
    )

    assert suspend_application(approved, actor=reviewer(), reason=REASON) is True

    stored = _stored(owned)
    assert stored.suspended_at is not None
    assert not stored.is_approved
    assert not AccessToken.objects.filter(application=approved).exists()
    assert not Grant.objects.filter(application=approved).exists()
    assert not IDToken.objects.filter(application=approved).exists()
    refresh = RefreshToken.objects.get(pk=tokens["refresh"].pk)
    assert refresh.revoked is not None
    # Another application's tokens stay.
    assert AccessToken.objects.filter(pk=other["access"].pk).exists()
    assert RefreshToken.objects.get(pk=other["refresh"].pk).revoked is None
    event = _events(owned)[-1]
    assert event.action == AuditAction.OAUTH_APP_SUSPEND
    assert event.reason == REASON
    assert event.after["credentials_ended"] == 4


def test_suspend_of_an_unapproved_application_is_refused(
    owned: PartnerApplication, moderator: "_User"
) -> None:
    with pytest.raises(ApprovalRefused):
        suspend_application(owned, actor=moderator, reason=REASON)

    assert _stored(owned).suspended_at is None
    assert _events(owned) == []


def test_suspend_twice_records_once(
    owned: PartnerApplication, moderator: "_User"
) -> None:
    approved = _approved(owned, moderator)
    suspend_application(approved, actor=reviewer(), reason=REASON)

    assert suspend_application(approved, actor=reviewer(), reason=REASON) is False

    assert len(_events(owned, AuditAction.OAUTH_APP_SUSPEND)) == 1


def test_suspend_clears_a_pending_widening(
    platform: PartnerApplication, moderator: "_User"
) -> None:
    approved = _approved(platform, reviewer(), ScopeSet.READ_ONLY)
    # A widening needs an open production access request (#430).
    open_request(approved)
    approve_application(
        approved, actor=moderator, scope_set=ScopeSet.SUBMITTER, reason=REASON
    )

    suspend_application(approved, actor=reviewer(), reason=REASON)

    assert _stored(platform).first_approved_at is None


def test_a_suspended_application_cannot_be_approved(
    owned: PartnerApplication, moderator: "_User"
) -> None:
    approved = _approved(owned, moderator, ScopeSet.READ_ONLY)
    suspend_application(approved, actor=reviewer(), reason=REASON)

    with pytest.raises(ApprovalRefused, match="suspended"):
        approve_application(
            approved, actor=reviewer(), scope_set=ScopeSet.SUBMITTER, reason=REASON
        )


def test_unsuspend_restores_the_approval(
    owned: PartnerApplication, moderator: "_User"
) -> None:
    approved = _approved(owned, moderator)
    suspend_application(approved, actor=reviewer(), reason=REASON)

    assert unsuspend_application(approved, actor=reviewer(), reason=REASON) is True

    stored = _stored(owned)
    assert stored.suspended_at is None
    assert stored.is_approved
    event = _events(owned)[-1]
    assert event.action == AuditAction.OAUTH_APP_UNSUSPEND
    assert event.reason == REASON


def test_unsuspend_checks_the_approval_rules(
    owned: PartnerApplication, moderator: "_User"
) -> None:
    approved = _approved(owned, moderator)
    suspend_application(approved, actor=reviewer(), reason=REASON)
    PartnerApplication.objects.filter(pk=owned.pk).update(
        redirect_uris="http://partner.example.com/callback"
    )

    with pytest.raises(ApprovalRefused, match="https"):
        unsuspend_application(approved, actor=reviewer(), reason=REASON)

    assert _stored(owned).suspended_at is not None


def test_unsuspend_of_an_application_not_suspended_records_nothing(
    owned: PartnerApplication, moderator: "_User"
) -> None:
    approved = _approved(owned, moderator)

    assert unsuspend_application(approved, actor=reviewer(), reason=REASON) is False

    assert _events(owned, AuditAction.OAUTH_APP_UNSUSPEND) == []


# Revoke.


def test_revoke_is_permanent_and_ends_every_token(
    owned: PartnerApplication, moderator: "_User"
) -> None:
    approved = _approved(owned, moderator)
    tokens = _tokens(approved)

    assert revoke_application(approved, actor=reviewer(), reason=REASON) is True

    stored = _stored(owned)
    assert stored.revoked_at is not None
    assert stored.approved_at is None
    assert stored.approved_by_id is None
    assert stored.scope_set == ScopeSet.NONE
    assert stored.suspended_at is None
    assert not stored.is_approved
    assert not AccessToken.objects.filter(application=approved).exists()
    assert RefreshToken.objects.get(pk=tokens["refresh"].pk).revoked is not None
    event = _events(owned)[-1]
    assert event.action == AuditAction.OAUTH_APP_REVOKE
    assert event.reason == REASON


def test_revoke_of_a_suspended_application(
    owned: PartnerApplication, moderator: "_User"
) -> None:
    approved = _approved(owned, moderator)
    suspend_application(approved, actor=reviewer(), reason=REASON)

    revoke_application(approved, actor=reviewer(), reason=REASON)

    stored = _stored(owned)
    assert stored.revoked_at is not None
    assert stored.suspended_at is None


def test_revoke_of_an_unapproved_application(
    platform: PartnerApplication, moderator: "_User"
) -> None:
    approve_application(
        platform, actor=moderator, scope_set=ScopeSet.SUBMITTER, reason=REASON
    )

    assert revoke_application(platform, actor=reviewer(), reason=REASON) is True

    stored = _stored(platform)
    assert stored.revoked_at is not None
    assert stored.first_approved_at is None


def test_revoke_twice_records_once(
    owned: PartnerApplication, moderator: "_User"
) -> None:
    revoke_application(owned, actor=moderator, reason=REASON)

    assert revoke_application(owned, actor=reviewer(), reason=REASON) is False

    assert len(_events(owned, AuditAction.OAUTH_APP_REVOKE)) == 1


@pytest.mark.parametrize(
    "call",
    [
        lambda app, actor: approve_application(
            app, actor=actor, scope_set=ScopeSet.SUBMITTER, reason=REASON
        ),
        lambda app, actor: reject_application(app, actor=actor, reason=REASON),
        lambda app, actor: suspend_application(app, actor=actor, reason=REASON),
        lambda app, actor: unsuspend_application(app, actor=actor, reason=REASON),
        lambda app, actor: set_scope_set(
            app, actor=actor, scope_set=ScopeSet.READ_ONLY, reason=REASON
        ),
    ],
)
def test_a_revoked_application_is_refused_every_action(
    owned: PartnerApplication, moderator: "_User", call: Any
) -> None:
    revoke_application(owned, actor=moderator, reason=REASON)

    with pytest.raises(ApprovalRefused, match="revoked"):
        call(owned, reviewer())

    assert _stored(owned).approved_at is None
    assert len(_events(owned)) == 1


# Set Scope Set.


def test_set_scope_set_narrows(owned: PartnerApplication, moderator: "_User") -> None:
    approved = _approved(owned, moderator)

    changed = set_scope_set(
        approved, actor=reviewer(), scope_set=ScopeSet.READ_ONLY, reason=REASON
    )

    assert changed is True
    assert _stored(owned).scope_set == ScopeSet.READ_ONLY
    event = _events(owned)[-1]
    assert event.action == AuditAction.OAUTH_APP_SCOPE_SET
    assert event.before["scope_set"] == ScopeSet.SUBMITTER
    assert event.after["scope_set"] == ScopeSet.READ_ONLY
    assert event.reason == REASON


def test_set_scope_set_never_widens(
    owned: PartnerApplication, moderator: "_User"
) -> None:
    approved = _approved(owned, moderator, ScopeSet.READ_ONLY)

    with pytest.raises(ApprovalRefused, match="Approve to widen"):
        set_scope_set(
            approved, actor=reviewer(), scope_set=ScopeSet.SUBMITTER, reason=REASON
        )

    assert _stored(owned).scope_set == ScopeSet.READ_ONLY


def test_set_scope_set_fills_an_empty_set(
    owned: PartnerApplication, moderator: "_User"
) -> None:
    approved = _approved(owned, moderator)
    # Approved before #28: no Scope Set.
    PartnerApplication.objects.filter(pk=owned.pk).update(scope_set=ScopeSet.NONE)

    set_scope_set(
        approved, actor=reviewer(), scope_set=ScopeSet.SUBMITTER, reason=REASON
    )

    assert _stored(owned).scope_set == ScopeSet.SUBMITTER


def test_set_scope_set_stays_within_the_requested_set(moderator: "_User") -> None:
    application = reviewable_application(
        ScopeSet.READ_ONLY, organizer=verified_organizer()
    )
    approved = _approved(application, moderator, ScopeSet.READ_ONLY)
    PartnerApplication.objects.filter(pk=application.pk).update(scope_set=ScopeSet.NONE)

    with pytest.raises(ApprovalRefused, match=WIDER_THAN_REQUESTED):
        set_scope_set(
            approved, actor=reviewer(), scope_set=ScopeSet.SUBMITTER, reason=REASON
        )


def test_set_scope_set_of_an_unapproved_application_is_refused(
    owned: PartnerApplication, moderator: "_User"
) -> None:
    with pytest.raises(ApprovalRefused):
        set_scope_set(
            owned, actor=moderator, scope_set=ScopeSet.READ_ONLY, reason=REASON
        )

    assert _events(owned) == []


def test_set_scope_set_to_the_same_set_records_nothing(
    owned: PartnerApplication, moderator: "_User"
) -> None:
    approved = _approved(owned, moderator)

    assert (
        set_scope_set(
            approved, actor=reviewer(), scope_set=ScopeSet.SUBMITTER, reason=REASON
        )
        is False
    )

    assert _events(owned, AuditAction.OAUTH_APP_SCOPE_SET) == []


def test_set_scope_set_clears_a_pending_widening(
    platform: PartnerApplication, moderator: "_User"
) -> None:
    approved = _approved(platform, reviewer(), ScopeSet.SUBMITTER)
    # Approved before #28: no Scope Set, so approving a set widens it.
    PartnerApplication.objects.filter(pk=platform.pk).update(scope_set=ScopeSet.NONE)
    open_request(approved)
    approve_application(
        approved, actor=moderator, scope_set=ScopeSet.SUBMITTER, reason=REASON
    )
    assert _stored(platform).first_approved_at is not None

    set_scope_set(
        approved, actor=reviewer(), scope_set=ScopeSet.READ_ONLY, reason=REASON
    )

    stored = _stored(platform)
    assert stored.scope_set == ScopeSet.READ_ONLY
    assert stored.first_approved_at is None
    assert stored.first_approved_by_id is None


def test_set_scope_set_needs_a_valid_scope_set(
    owned: PartnerApplication, moderator: "_User"
) -> None:
    approved = _approved(owned, moderator)

    with pytest.raises(ValueError, match="Scope Set"):
        set_scope_set(approved, actor=reviewer(), scope_set="", reason=REASON)


# Token revocation on its own.


def test_revoke_tokens_counts_what_it_ended(
    owned: PartnerApplication, moderator: "_User"
) -> None:
    approved = _approved(owned, moderator)
    _tokens(approved)

    assert revoke_tokens(approved) == 4
    assert revoke_tokens(approved) == 0


def test_revoke_tokens_keeps_an_already_revoked_refresh_token(
    owned: PartnerApplication, moderator: "_User"
) -> None:
    approved = _approved(owned, moderator)
    tokens = _tokens(approved)
    earlier = timezone.now() - timedelta(days=1)
    RefreshToken.objects.filter(pk=tokens["refresh"].pk).update(revoked=earlier)

    revoke_tokens(approved)

    assert RefreshToken.objects.get(pk=tokens["refresh"].pk).revoked == earlier


def test_is_platform() -> None:
    assert is_platform(PartnerApplicationFactory.create())
    assert not is_platform(
        PartnerApplicationFactory.create(organizer=OrganizerFactory.create())
    )
