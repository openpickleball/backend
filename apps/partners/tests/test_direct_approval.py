"""The approval for direct submission (issue #554, ADR 0128).

A moderator-set approval, separate from production approval, that lets
an approved application record matches with no Event (wired by #555).
Every application, platform or Organizer-owned, needs two different
moderators. Only ``apps.partners.approval`` writes the direct fields,
through ``update_fields``; each step records one Audit Event, and a
withdrawal ends no token. Made-up data only.
"""

import secrets
from collections.abc import Callable
from datetime import timedelta
from typing import TYPE_CHECKING, Any

import pytest
from allauth.mfa.models import Authenticator
from django.contrib.contenttypes.models import ContentType
from django.utils import timezone
from oauth2_provider.models import get_access_token_model

from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs.models import Organizer
from apps.clubs.tests.factories import OrganizerMemberFactory, verified_organizer
from apps.emails.models import QueuedEmail
from apps.partners.approval import (
    DIRECT_FIRST_STALE,
    DIRECT_NEEDS_APPROVAL,
    DIRECT_NEEDS_MATCHES_WRITE,
    DIRECT_SAME_MODERATOR,
    ORGANIZER_NOT_VERIFIED,
    OWNER_NOT_ORGANIZER_ADMIN,
    OWNER_PROBLEM,
    REVOKED,
    SUSPENDED,
    ApprovalOutcome,
    ApprovalRefused,
    NotAllowedToReview,
    approve_direct,
    direct_problem,
    revoke_application,
    set_scope_set,
    suspend_application,
    unsuspend_application,
    withdraw_direct,
)
from apps.partners.models import DIRECT_FIELDS, PartnerApplication
from apps.partners.scopes import ScopeSet
from apps.partners.tests.factories import approve, reviewable_application, reviewer

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

pytestmark = pytest.mark.django_db

REASON = "Made-up direct submission review reason."
AccessToken = get_access_token_model()
SNAPSHOT_KEYS = set(DIRECT_FIELDS)


def _approved(
    scope_set: ScopeSet = ScopeSet.SUBMITTER, **kwargs: Any
) -> PartnerApplication:
    """An application that meets the production approval rules and is
    approved with ``scope_set`` (a test shortcut), with no request open."""
    application = reviewable_application(scope_set, **kwargs)
    application.production_requested_at = None
    application.save(update_fields=["production_requested_at"])
    return approve(application, scope_set)


@pytest.fixture
def platform() -> PartnerApplication:
    return _approved()


@pytest.fixture
def owned() -> PartnerApplication:
    return _approved(organizer=verified_organizer())


@pytest.fixture
def moderator() -> "_User":
    return reviewer()


def _stored(application: PartnerApplication) -> PartnerApplication:
    return PartnerApplication.objects.get(pk=application.pk)


def _events(application: PartnerApplication, action: str) -> list[Any]:
    return list(
        AuditEvent.objects.filter(
            target_content_type=ContentType.objects.get_for_model(PartnerApplication),
            target_object_id=str(application.pk),
            action=action,
        ).order_by("pk")
    )


def _approve_both(application: PartnerApplication) -> tuple["_User", "_User"]:
    first, second = reviewer(), reviewer()
    approve_direct(application, actor=first, reason=REASON)
    approve_direct(application, actor=second, reason=REASON)
    return first, second


# Two moderators, for every application.


@pytest.mark.parametrize("kind", ["platform", "owned"])
def test_every_application_needs_two_moderators(
    kind: str, request: pytest.FixtureRequest
) -> None:
    application: PartnerApplication = request.getfixturevalue(kind)
    first_moderator, second_moderator = reviewer(), reviewer()
    emails = QueuedEmail.objects.count()

    first = approve_direct(application, actor=first_moderator, reason=REASON)

    assert first == ApprovalOutcome.FIRST_RECORDED
    stored = _stored(application)
    assert stored.direct_approved_at is None
    assert stored.direct_first_approved_by_id == first_moderator.pk
    assert application.direct_first_approved_at == stored.direct_first_approved_at

    final = approve_direct(application, actor=second_moderator, reason=REASON)

    assert final == ApprovalOutcome.APPROVED
    stored = _stored(application)
    assert stored.direct_approved_at is not None
    assert stored.direct_approved_by_id == second_moderator.pk
    assert stored.direct_first_approved_at is None
    assert stored.direct_first_approved_by_id is None
    assert application.direct_approved_at == stored.direct_approved_at
    assert application.direct_first_approved_at is None
    events = _events(application, AuditAction.OAUTH_APP_DIRECT_APPROVE)
    assert [event.after["stage"] for event in events] == ["first", "final"]
    assert [event.actor_user_id for event in events] == [
        first_moderator.pk,
        second_moderator.pk,
    ]
    for event in events:
        assert event.reason == REASON
        assert set(event.before) == SNAPSHOT_KEYS
        assert set(event.after) == {*SNAPSHOT_KEYS, "stage"}
        text = f"{event.before} {event.after}"
        assert application.name not in text
        assert application.security_contact_email not in text
    assert events[1].before["direct_first_approved_by"] == first_moderator.pk
    assert events[1].after["direct_approved_by"] == second_moderator.pk
    # Direct authority sends no email.
    assert QueuedEmail.objects.count() == emails


def test_approving_again_changes_nothing(owned: PartnerApplication) -> None:
    _approve_both(owned)

    outcome = approve_direct(owned, actor=reviewer(), reason=REASON)

    assert outcome == ApprovalOutcome.UNCHANGED
    assert len(_events(owned, AuditAction.OAUTH_APP_DIRECT_APPROVE)) == 2


@pytest.mark.parametrize("kind", ["platform", "owned"])
def test_the_same_moderator_cannot_approve_twice(
    kind: str, request: pytest.FixtureRequest, moderator: "_User"
) -> None:
    application: PartnerApplication = request.getfixturevalue(kind)
    approve_direct(application, actor=moderator, reason=REASON)

    with pytest.raises(NotAllowedToReview, match=DIRECT_SAME_MODERATOR):
        approve_direct(application, actor=moderator, reason=REASON)

    stored = _stored(application)
    assert stored.direct_approved_at is None
    assert stored.direct_first_approved_by_id == moderator.pk
    assert len(_events(application, AuditAction.OAUTH_APP_DIRECT_APPROVE)) == 1


def _deactivate(account: "_User", application: PartnerApplication) -> None:
    type(account).objects.filter(pk=account.pk).update(is_active=False)


def _drop_permission(account: "_User", application: PartnerApplication) -> None:
    account.user_permissions.clear()


def _drop_mfa(account: "_User", application: PartnerApplication) -> None:
    Authenticator.objects.filter(user_id=account.pk).delete()


def _join_organizer(account: "_User", application: PartnerApplication) -> None:
    OrganizerMemberFactory.create(
        organizer_id=application.organizer_id, account=account
    )


@pytest.mark.parametrize(
    "change", [_deactivate, _drop_permission, _drop_mfa, _join_organizer]
)
def test_a_first_approval_that_no_longer_counts_is_refused(
    owned: PartnerApplication,
    moderator: "_User",
    change: Callable[["_User", PartnerApplication], None],
) -> None:
    approve_direct(owned, actor=moderator, reason=REASON)
    change(moderator, owned)

    with pytest.raises(ApprovalRefused, match=DIRECT_FIRST_STALE):
        approve_direct(owned, actor=reviewer(), reason=REASON)

    stored = _stored(owned)
    assert stored.direct_approved_at is None
    assert stored.direct_first_approved_by_id == moderator.pk
    assert len(_events(owned, AuditAction.OAUTH_APP_DIRECT_APPROVE)) == 1


# Who may review.


def _without_permission() -> "_User":
    account: _User = UserFactory.create(mfa=True, is_staff=True)
    return account


def _without_mfa() -> "_User":
    account = reviewer()
    Authenticator.objects.filter(user_id=account.pk).delete()
    return account


def _inactive() -> "_User":
    account = reviewer()
    type(account).objects.filter(pk=account.pk).update(is_active=False)
    return account


@pytest.mark.parametrize("make", [_without_permission, _without_mfa, _inactive])
@pytest.mark.parametrize("service", [approve_direct, withdraw_direct])
def test_an_actor_that_may_not_review_is_refused(
    owned: PartnerApplication,
    make: Callable[[], "_User"],
    service: Callable[..., Any],
) -> None:
    approve_direct(owned, actor=reviewer(), reason=REASON)

    with pytest.raises(NotAllowedToReview):
        service(owned, actor=make(), reason=REASON)

    assert _stored(owned).direct_first_approved_at is not None
    assert len(_events(owned, AuditAction.OAUTH_APP_DIRECT_APPROVE)) == 1
    assert _events(owned, AuditAction.OAUTH_APP_DIRECT_WITHDRAW) == []


@pytest.mark.parametrize("service", [approve_direct, withdraw_direct])
def test_the_owner_cannot_review(
    owned: PartnerApplication, service: Callable[..., Any]
) -> None:
    approve_direct(owned, actor=reviewer(), reason=REASON)
    account = reviewer()
    PartnerApplication.objects.filter(pk=owned.pk).update(user=account)

    with pytest.raises(NotAllowedToReview):
        service(owned, actor=account, reason=REASON)

    assert _stored(owned).direct_first_approved_at is not None


@pytest.mark.parametrize("service", [approve_direct, withdraw_direct])
def test_a_member_of_the_owning_organizer_cannot_review(
    owned: PartnerApplication, service: Callable[..., Any]
) -> None:
    approve_direct(owned, actor=reviewer(), reason=REASON)
    account = reviewer()
    OrganizerMemberFactory.create(organizer_id=owned.organizer_id, account=account)

    with pytest.raises(NotAllowedToReview):
        service(owned, actor=account, reason=REASON)

    assert _stored(owned).direct_first_approved_at is not None


@pytest.mark.parametrize("reason", ["", "   ", "x" * 1001])
@pytest.mark.parametrize("service", [approve_direct, withdraw_direct])
def test_a_reason_is_needed(
    owned: PartnerApplication,
    moderator: "_User",
    reason: str,
    service: Callable[..., Any],
) -> None:
    approve_direct(owned, actor=reviewer(), reason=REASON)

    with pytest.raises(ValueError, match="Give a reason"):
        service(owned, actor=moderator, reason=reason)

    assert _stored(owned).direct_first_approved_at is not None


# The rules.


def test_an_unapproved_application_is_refused(moderator: "_User") -> None:
    application = reviewable_application(organizer=verified_organizer())

    with pytest.raises(ApprovalRefused, match=DIRECT_NEEDS_APPROVAL):
        approve_direct(application, actor=moderator, reason=REASON)

    assert _events(application, AuditAction.OAUTH_APP_DIRECT_APPROVE) == []


def test_a_suspended_application_is_refused(
    owned: PartnerApplication, moderator: "_User"
) -> None:
    suspend_application(owned, actor=moderator, reason=REASON)

    with pytest.raises(ApprovalRefused, match=SUSPENDED):
        approve_direct(owned, actor=reviewer(), reason=REASON)


def test_a_revoked_application_is_refused(
    owned: PartnerApplication, moderator: "_User"
) -> None:
    revoke_application(owned, actor=moderator, reason=REASON)

    with pytest.raises(ApprovalRefused, match=REVOKED):
        approve_direct(owned, actor=reviewer(), reason=REASON)


def test_a_read_only_scope_set_is_refused(moderator: "_User") -> None:
    application = _approved(ScopeSet.READ_ONLY, organizer=verified_organizer())

    with pytest.raises(ApprovalRefused, match=DIRECT_NEEDS_MATCHES_WRITE):
        approve_direct(application, actor=moderator, reason=REASON)


def test_a_second_approval_after_narrowing_is_refused(
    owned: PartnerApplication, moderator: "_User"
) -> None:
    approve_direct(owned, actor=moderator, reason=REASON)
    set_scope_set(owned, actor=reviewer(), scope_set=ScopeSet.READ_ONLY, reason=REASON)

    with pytest.raises(ApprovalRefused, match=DIRECT_NEEDS_MATCHES_WRITE):
        approve_direct(owned, actor=reviewer(), reason=REASON)


def test_an_owner_without_mfa_is_refused(
    platform: PartnerApplication, moderator: "_User"
) -> None:
    owner = platform.user
    assert owner is not None
    Authenticator.objects.filter(user_id=owner.pk).delete()

    with pytest.raises(ApprovalRefused, match=OWNER_PROBLEM):
        approve_direct(platform, actor=moderator, reason=REASON)


def test_an_inactive_owner_is_refused(
    platform: PartnerApplication, moderator: "_User"
) -> None:
    owner = platform.user
    assert owner is not None
    type(owner).objects.filter(pk=owner.pk).update(is_active=False)

    with pytest.raises(ApprovalRefused, match=OWNER_PROBLEM):
        approve_direct(platform, actor=moderator, reason=REASON)


def test_an_unverified_owning_organizer_is_refused(
    owned: PartnerApplication, moderator: "_User"
) -> None:
    assert owned.organizer_id is not None
    Organizer.objects.filter(pk=owned.organizer_id).update(
        verified_at=None, verified_by=None
    )

    with pytest.raises(ApprovalRefused, match=ORGANIZER_NOT_VERIFIED):
        approve_direct(owned, actor=moderator, reason=REASON)


def test_an_owner_no_longer_admin_is_refused(
    owned: PartnerApplication, moderator: "_User"
) -> None:
    owned.organizer.members.filter(account_id=owned.user_id).delete()  # type: ignore[union-attr]

    with pytest.raises(ApprovalRefused, match=OWNER_NOT_ORGANIZER_ADMIN):
        approve_direct(owned, actor=moderator, reason=REASON)


def test_a_second_approval_checks_the_rules_again(
    owned: PartnerApplication, moderator: "_User"
) -> None:
    approve_direct(owned, actor=moderator, reason=REASON)
    assert owned.organizer_id is not None
    Organizer.objects.filter(pk=owned.organizer_id).update(
        verified_at=None, verified_by=None
    )

    with pytest.raises(ApprovalRefused, match=ORGANIZER_NOT_VERIFIED):
        approve_direct(owned, actor=reviewer(), reason=REASON)

    assert _stored(owned).direct_approved_at is None


def test_direct_problem_reads_only(
    owned: PartnerApplication, platform: PartnerApplication
) -> None:
    assert direct_problem(owned) is None
    assert direct_problem(platform) is None
    assert _events(owned, AuditAction.OAUTH_APP_DIRECT_APPROVE) == []


def test_direct_problem_names_each_rule(moderator: "_User") -> None:
    assert direct_problem(reviewable_application()) == DIRECT_NEEDS_APPROVAL
    assert direct_problem(_approved(ScopeSet.READ_ONLY)) == DIRECT_NEEDS_MATCHES_WRITE
    suspended = _approved()
    suspend_application(suspended, actor=moderator, reason=REASON)
    assert direct_problem(suspended) == SUSPENDED
    revoked = _approved()
    revoke_application(revoked, actor=moderator, reason=REASON)
    assert direct_problem(revoked) == REVOKED


# Withdrawal.


def _client_credentials_token(application: PartnerApplication) -> Any:
    return AccessToken.objects.create(
        application=application,
        user=None,
        token="",
        token_checksum=secrets.token_hex(32),
        expires=timezone.now() + timedelta(hours=1),
        scope="matches:write",
    )


def test_withdrawal_clears_the_approval_and_ends_no_token(
    owned: PartnerApplication,
) -> None:
    _approve_both(owned)
    token = _client_credentials_token(owned)

    assert withdraw_direct(owned, actor=reviewer(), reason=REASON) is True

    stored = _stored(owned)
    assert stored.direct_approved_at is None
    assert stored.direct_approved_by_id is None
    assert owned.direct_approved_at is None
    assert AccessToken.objects.filter(pk=token.pk).exists()
    (event,) = _events(owned, AuditAction.OAUTH_APP_DIRECT_WITHDRAW)
    assert event.reason == REASON
    assert event.before["direct_approved_at"] is not None
    assert event.after["direct_approved_at"] is None
    assert set(event.before) == SNAPSHOT_KEYS
    assert set(event.after) == SNAPSHOT_KEYS


def test_withdrawal_clears_a_pending_first_approval(
    platform: PartnerApplication, moderator: "_User"
) -> None:
    approve_direct(platform, actor=moderator, reason=REASON)

    assert withdraw_direct(platform, actor=reviewer(), reason=REASON) is True

    stored = _stored(platform)
    assert stored.direct_first_approved_at is None
    assert stored.direct_first_approved_by_id is None
    (event,) = _events(platform, AuditAction.OAUTH_APP_DIRECT_WITHDRAW)
    assert event.before["direct_first_approved_by"] == moderator.pk


def test_the_first_moderator_may_withdraw_their_own_first_approval(
    platform: PartnerApplication, moderator: "_User"
) -> None:
    approve_direct(platform, actor=moderator, reason=REASON)

    assert withdraw_direct(platform, actor=moderator, reason=REASON) is True

    assert _stored(platform).direct_first_approved_at is None


def test_withdrawing_nothing_records_nothing(
    owned: PartnerApplication, moderator: "_User"
) -> None:
    assert withdraw_direct(owned, actor=moderator, reason=REASON) is False

    assert _events(owned, AuditAction.OAUTH_APP_DIRECT_WITHDRAW) == []


def test_withdrawal_is_allowed_on_a_suspended_application(
    owned: PartnerApplication,
) -> None:
    _approve_both(owned)
    suspend_application(owned, actor=reviewer(), reason=REASON)

    assert withdraw_direct(owned, actor=reviewer(), reason=REASON) is True

    stored = _stored(owned)
    assert stored.direct_approved_at is None
    assert stored.suspended_at is not None


@pytest.mark.parametrize("approved", [True, False])
def test_withdrawal_is_refused_on_a_revoked_application(
    owned: PartnerApplication, approved: bool
) -> None:
    if approved:
        _approve_both(owned)
    revoke_application(owned, actor=reviewer(), reason=REASON)

    with pytest.raises(ApprovalRefused, match=REVOKED):
        withdraw_direct(owned, actor=reviewer(), reason=REASON)

    assert (_stored(owned).direct_approved_at is not None) is approved
    assert _events(owned, AuditAction.OAUTH_APP_DIRECT_WITHDRAW) == []


# Suspension, unsuspension, and revocation leave the direct fields.


def _direct_state(application: PartnerApplication) -> dict[str, Any]:
    stored = _stored(application)
    return {
        name: getattr(stored, f"{name}_id", None) or getattr(stored, name)
        for name in DIRECT_FIELDS
    }


@pytest.mark.parametrize("stage", ["first", "final"])
def test_suspension_and_unsuspension_keep_the_direct_fields(
    owned: PartnerApplication, stage: str
) -> None:
    if stage == "first":
        approve_direct(owned, actor=reviewer(), reason=REASON)
    else:
        _approve_both(owned)
    kept = _direct_state(owned)

    suspend_application(owned, actor=reviewer(), reason=REASON)

    assert _direct_state(owned) == kept
    assert owned.suspended_at is not None

    unsuspend_application(owned, actor=reviewer(), reason=REASON)

    assert _direct_state(owned) == kept
    assert _stored(owned).suspended_at is None


@pytest.mark.parametrize("kind", ["platform", "owned"])
@pytest.mark.parametrize("stage", ["first", "final"])
def test_revocation_keeps_the_direct_fields(
    kind: str, stage: str, request: pytest.FixtureRequest
) -> None:
    application: PartnerApplication = request.getfixturevalue(kind)
    if stage == "first":
        approve_direct(application, actor=reviewer(), reason=REASON)
    else:
        _approve_both(application)
    kept = _direct_state(application)

    assert revoke_application(application, actor=reviewer(), reason=REASON)

    stored = _stored(application)
    assert stored.revoked_at is not None
    assert stored.approved_at is None
    assert _direct_state(application) == kept
    assert not stored.is_approved
