"""Raising the request clears a pending first approval (#430).

The owner's decision 3: raising the requested Scope Set from read only to
submitter goes back to review. A platform's pending first approval named
the old set, so it is cleared under the application lock, and the
``oauth_app.request`` event records the first approval before and after.
Otherwise a second moderator could complete read only and close the raised
request. Made-up data only.
"""

from typing import Any

import pytest
from django.contrib.contenttypes.models import ContentType

from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.partners.approval import (
    ApprovalOutcome,
    ApprovalRefused,
    approve_application,
)
from apps.partners.models import PartnerApplication
from apps.partners.registration import request_production_access
from apps.partners.scopes import ScopeSet
from apps.partners.tests.factories import reviewable_application, reviewer

pytestmark = pytest.mark.django_db

REASON = "Made-up review reason."
FIRST = {"first_approved_at", "first_approved_by", "first_approved_scope_set"}


def _platform_with_first_approval() -> PartnerApplication:
    application = reviewable_application(
        ScopeSet.READ_ONLY, user=UserFactory.create(mfa=True)
    )
    outcome = approve_application(
        application, actor=reviewer(), scope_set=ScopeSet.READ_ONLY, reason=REASON
    )
    assert outcome == ApprovalOutcome.FIRST_RECORDED
    return PartnerApplication.objects.get(pk=application.pk)


def _raise(application: PartnerApplication) -> None:
    owner = application.user
    assert owner is not None
    assert request_production_access(
        actor=owner,
        client_id=application.client_id,
        requested_scope_set=ScopeSet.SUBMITTER,
    )


def _request_event(application: PartnerApplication) -> Any:
    return AuditEvent.objects.get(
        action=AuditAction.OAUTH_APP_REQUEST,
        target_content_type=ContentType.objects.get_for_model(PartnerApplication),
        target_object_id=str(application.pk),
    )


def test_raising_the_request_clears_a_pending_first_approval() -> None:
    application = _platform_with_first_approval()

    _raise(application)

    stored = PartnerApplication.objects.get(pk=application.pk)
    assert stored.requested_scope_set == ScopeSet.SUBMITTER
    assert stored.first_approved_at is None
    assert stored.first_approved_by_id is None
    assert stored.first_approved_scope_set == ScopeSet.NONE
    assert stored.production_requested_at is not None


def test_the_request_event_records_the_first_approval() -> None:
    application = _platform_with_first_approval()

    _raise(application)

    event = _request_event(application)
    assert set(event.before) >= FIRST
    assert set(event.after) >= FIRST
    assert event.before["first_approved_at"] is not None
    assert event.before["first_approved_scope_set"] == ScopeSet.READ_ONLY
    assert event.after["first_approved_at"] is None


def test_a_second_moderator_cannot_complete_the_old_set() -> None:
    application = _platform_with_first_approval()
    _raise(application)

    outcome = approve_application(
        PartnerApplication.objects.get(pk=application.pk),
        actor=reviewer(),
        scope_set=ScopeSet.READ_ONLY,
        reason=REASON,
    )

    assert outcome == ApprovalOutcome.FIRST_RECORDED
    assert PartnerApplication.objects.get(pk=application.pk).approved_at is None


def test_submitter_can_then_be_granted_by_two_moderators() -> None:
    application = _platform_with_first_approval()
    _raise(application)

    approve_application(
        PartnerApplication.objects.get(pk=application.pk),
        actor=reviewer(),
        scope_set=ScopeSet.SUBMITTER,
        reason=REASON,
    )
    outcome = approve_application(
        PartnerApplication.objects.get(pk=application.pk),
        actor=reviewer(),
        scope_set=ScopeSet.SUBMITTER,
        reason=REASON,
    )

    assert outcome == ApprovalOutcome.APPROVED
    assert PartnerApplication.objects.get(pk=application.pk).scope_set == (
        ScopeSet.SUBMITTER
    )


def test_nothing_is_refused_for_the_old_first_approval() -> None:
    application = _platform_with_first_approval()
    _raise(application)

    try:
        approve_application(
            PartnerApplication.objects.get(pk=application.pk),
            actor=reviewer(),
            scope_set=ScopeSet.SUBMITTER,
            reason=REASON,
        )
    except ApprovalRefused as error:  # pragma: no cover - the defect
        pytest.fail(f"refused: {error}")
