"""Approval needs an open production access request (#430).

The owner's decision 1: approval and widening are allowed only while a
request is open. An approval closes it; a platform's first approval
keeps it open. Rejection and revocation close it; suspension and
unsuspension leave it alone. Made-up data only.
"""

from typing import TYPE_CHECKING

import pytest
from django.contrib.contenttypes.models import ContentType

from apps.audit.models import AuditEvent
from apps.clubs.tests.factories import verified_organizer
from apps.partners.approval import (
    NO_REQUEST,
    REJECT_APPROVED,
    ApprovalOutcome,
    ApprovalRefused,
    approval_problem,
    approve_application,
    reject_application,
    revoke_application,
    suspend_application,
    unsuspend_application,
)
from apps.partners.models import PartnerApplication
from apps.partners.scopes import ScopeSet
from apps.partners.tests.factories import (
    open_request,
    reviewable_application,
    reviewer,
)

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

pytestmark = pytest.mark.django_db

REASON = "Made-up review reason."


def _stored(application: PartnerApplication) -> PartnerApplication:
    return PartnerApplication.objects.get(pk=application.pk)


def _closed(application: PartnerApplication) -> PartnerApplication:
    PartnerApplication.objects.filter(pk=application.pk).update(
        production_requested_at=None
    )
    return _stored(application)


def _events(application: PartnerApplication) -> list[AuditEvent]:
    return list(
        AuditEvent.objects.filter(
            target_content_type=ContentType.objects.get_for_model(PartnerApplication),
            target_object_id=str(application.pk),
        ).order_by("pk")
    )


@pytest.fixture
def owned() -> PartnerApplication:
    return reviewable_application(organizer=verified_organizer())


@pytest.fixture
def moderator() -> "_User":
    return reviewer()


def test_a_reviewable_application_has_a_request_open() -> None:
    assert reviewable_application().production_requested_at is not None


def test_approval_without_an_open_request_is_refused(
    owned: PartnerApplication, moderator: "_User"
) -> None:
    application = _closed(owned)

    with pytest.raises(ApprovalRefused) as raised:
        approve_application(
            application, actor=moderator, scope_set=ScopeSet.SUBMITTER, reason=REASON
        )

    assert str(raised.value) == NO_REQUEST
    assert _stored(owned).approved_at is None
    assert _events(owned) == []


def test_approval_problem_reports_no_open_request(owned: PartnerApplication) -> None:
    assert approval_problem(_closed(owned), ScopeSet.SUBMITTER) == NO_REQUEST


def test_an_approval_closes_the_request(
    owned: PartnerApplication, moderator: "_User"
) -> None:
    outcome = approve_application(
        owned, actor=moderator, scope_set=ScopeSet.SUBMITTER, reason=REASON
    )

    assert outcome == ApprovalOutcome.APPROVED
    assert _stored(owned).production_requested_at is None
    assert owned.production_requested_at is None
    (event,) = _events(owned)
    assert event.before["production_requested_at"] is not None
    assert event.after["production_requested_at"] is None


def test_a_narrower_approval_closes_the_request_too(
    owned: PartnerApplication, moderator: "_User"
) -> None:
    approve_application(
        owned, actor=moderator, scope_set=ScopeSet.READ_ONLY, reason=REASON
    )

    assert _stored(owned).production_requested_at is None


def test_a_platform_first_approval_keeps_the_request_open(
    moderator: "_User",
) -> None:
    platform = reviewable_application()

    outcome = approve_application(
        platform, actor=moderator, scope_set=ScopeSet.SUBMITTER, reason=REASON
    )

    assert outcome == ApprovalOutcome.FIRST_RECORDED
    assert _stored(platform).production_requested_at is not None
    approve_application(
        platform, actor=reviewer(), scope_set=ScopeSet.SUBMITTER, reason=REASON
    )
    assert _stored(platform).production_requested_at is None


def test_a_widening_needs_an_open_request(
    owned: PartnerApplication, moderator: "_User"
) -> None:
    approve_application(
        owned, actor=moderator, scope_set=ScopeSet.READ_ONLY, reason=REASON
    )

    with pytest.raises(ApprovalRefused, match=NO_REQUEST):
        approve_application(
            owned, actor=reviewer(), scope_set=ScopeSet.SUBMITTER, reason=REASON
        )

    open_request(owned)
    outcome = approve_application(
        owned, actor=reviewer(), scope_set=ScopeSet.SUBMITTER, reason=REASON
    )
    assert outcome == ApprovalOutcome.APPROVED
    assert _stored(owned).production_requested_at is None


def test_rejection_closes_the_request(
    owned: PartnerApplication, moderator: "_User"
) -> None:
    assert reject_application(owned, actor=moderator, reason=REASON) is True

    assert _stored(owned).production_requested_at is None
    assert owned.production_requested_at is None
    event = _events(owned)[-1]
    assert event.before["production_requested_at"] is not None
    assert event.after["production_requested_at"] is None


def test_a_widening_request_on_an_approved_application_can_be_rejected(
    owned: PartnerApplication, moderator: "_User"
) -> None:
    approve_application(
        owned, actor=moderator, scope_set=ScopeSet.READ_ONLY, reason=REASON
    )
    open_request(owned)

    assert reject_application(owned, actor=reviewer(), reason=REASON) is True

    stored = _stored(owned)
    assert stored.production_requested_at is None
    assert stored.is_approved
    assert stored.scope_set == ScopeSet.READ_ONLY


def test_an_approved_application_with_no_request_is_not_rejected(
    owned: PartnerApplication, moderator: "_User"
) -> None:
    approve_application(
        owned, actor=moderator, scope_set=ScopeSet.SUBMITTER, reason=REASON
    )

    with pytest.raises(ApprovalRefused) as raised:
        reject_application(owned, actor=reviewer(), reason=REASON)

    assert str(raised.value) == REJECT_APPROVED


def test_revocation_closes_the_request(
    owned: PartnerApplication, moderator: "_User"
) -> None:
    assert revoke_application(owned, actor=moderator, reason=REASON) is True

    stored = _stored(owned)
    assert stored.revoked_at is not None
    assert stored.production_requested_at is None


def test_suspension_and_unsuspension_leave_the_request_alone(
    owned: PartnerApplication, moderator: "_User"
) -> None:
    approve_application(
        owned, actor=moderator, scope_set=ScopeSet.READ_ONLY, reason=REASON
    )
    open_request(owned)

    suspend_application(owned, actor=reviewer(), reason=REASON)
    assert _stored(owned).production_requested_at is not None
    unsuspend_application(owned, actor=reviewer(), reason=REASON)

    assert _stored(owned).production_requested_at is not None


def test_unsuspension_does_not_need_an_open_request(
    owned: PartnerApplication, moderator: "_User"
) -> None:
    approve_application(
        owned, actor=moderator, scope_set=ScopeSet.SUBMITTER, reason=REASON
    )
    suspend_application(owned, actor=reviewer(), reason=REASON)
    assert _stored(owned).production_requested_at is None

    assert unsuspend_application(owned, actor=reviewer(), reason=REASON) is True

    assert _stored(owned).is_approved
