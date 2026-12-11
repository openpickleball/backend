"""One moderator cannot bring direct authority back (issue #554).

Narrowing the Scope Set to one without ``matches:write`` ends direct
authority for good: it clears the direct fields, so widening the set
again (one moderator for an Organizer-owned application) does not
restore it, and two new direct approvals are needed. Suspension clears a
pending first direct approval, as it clears production's pending first
one, and keeps a completed direct approval. Made-up data only.
"""

from typing import Any

import pytest
from django.contrib.contenttypes.models import ContentType

from apps.audit.models import AuditAction, AuditEvent
from apps.clubs.tests.factories import verified_organizer
from apps.matches.permissions import has_direct_authority
from apps.partners.approval import (
    ApprovalOutcome,
    approve_application,
    approve_direct,
    set_scope_set,
    suspend_application,
)
from apps.partners.models import DIRECT_FIELDS, PartnerApplication
from apps.partners.scopes import ScopeSet
from apps.partners.tests.factories import (
    approve,
    open_request,
    reviewable_application,
    reviewer,
)

pytestmark = pytest.mark.django_db

REASON = "Made-up direct submission review reason."


def _owned() -> PartnerApplication:
    application = reviewable_application(organizer=verified_organizer())
    application.production_requested_at = None
    application.save(update_fields=["production_requested_at"])
    return approve(application, ScopeSet.SUBMITTER)


def _stored(application: PartnerApplication) -> PartnerApplication:
    return PartnerApplication.objects.get(pk=application.pk)


def _event(application: PartnerApplication, action: str) -> Any:
    (event,) = AuditEvent.objects.filter(
        target_content_type=ContentType.objects.get_for_model(PartnerApplication),
        target_object_id=str(application.pk),
        action=action,
    )
    return event


def test_narrowing_then_widening_does_not_restore_direct_authority() -> None:
    application = _owned()
    approve_direct(application, actor=reviewer(), reason=REASON)
    approved_by = reviewer()
    approve_direct(application, actor=approved_by, reason=REASON)
    assert has_direct_authority(application)

    set_scope_set(
        application, actor=reviewer(), scope_set=ScopeSet.READ_ONLY, reason=REASON
    )

    stored = _stored(application)
    for name in DIRECT_FIELDS:
        assert getattr(stored, name) is None, name
    event = _event(application, AuditAction.OAUTH_APP_SCOPE_SET)
    assert event.before["direct_approved_by"] == approved_by.pk
    assert event.after["direct_approved_by"] is None
    assert event.after["direct_approved_at"] is None

    open_request(_stored(application))
    outcome = approve_application(
        application, actor=reviewer(), scope_set=ScopeSet.SUBMITTER, reason=REASON
    )

    assert outcome == ApprovalOutcome.APPROVED
    assert _stored(application).scope_set == ScopeSet.SUBMITTER
    assert has_direct_authority(application) is False
    first = approve_direct(application, actor=reviewer(), reason=REASON)
    assert first == ApprovalOutcome.FIRST_RECORDED
    assert has_direct_authority(application) is False


def test_narrowing_clears_a_pending_first_direct_approval() -> None:
    application = _owned()
    approve_direct(application, actor=reviewer(), reason=REASON)

    set_scope_set(
        application, actor=reviewer(), scope_set=ScopeSet.READ_ONLY, reason=REASON
    )

    stored = _stored(application)
    assert stored.direct_first_approved_at is None
    assert stored.direct_first_approved_by_id is None


def test_suspension_clears_a_pending_first_direct_approval() -> None:
    application = _owned()
    first_moderator = reviewer()
    approve_direct(application, actor=first_moderator, reason=REASON)

    suspend_application(application, actor=reviewer(), reason=REASON)

    stored = _stored(application)
    assert stored.direct_first_approved_at is None
    assert stored.direct_first_approved_by_id is None
    assert application.direct_first_approved_at is None
    event = _event(application, AuditAction.OAUTH_APP_SUSPEND)
    assert event.before["direct_first_approved_by"] == first_moderator.pk
    assert event.after["direct_first_approved_by"] is None


def test_suspension_keeps_a_completed_direct_approval() -> None:
    application = _owned()
    approve_direct(application, actor=reviewer(), reason=REASON)
    approved_by = reviewer()
    approve_direct(application, actor=approved_by, reason=REASON)

    suspend_application(application, actor=reviewer(), reason=REASON)

    stored = _stored(application)
    assert stored.direct_approved_by_id == approved_by.pk
    assert stored.direct_approved_at is not None
    event = _event(application, AuditAction.OAUTH_APP_SUSPEND)
    assert event.before["direct_approved_by"] == approved_by.pk
    assert event.after["direct_approved_by"] == approved_by.pk
