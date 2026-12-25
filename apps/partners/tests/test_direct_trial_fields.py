"""The application's trial on its stored row (#557, ADR 0128).

An application is in its trial while it has a direct submission approval
and ``direct_trial_ended_at`` is empty. The approval service keeps the
field through a suspension and clears it with the approval, so two new
direct approvals start a new trial. Made-up data only.
"""

from collections.abc import Callable
from datetime import datetime

import pytest
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.audit.models import AuditAction, AuditEvent
from apps.matches.tests.factories import direct_application
from apps.partners.approval import (
    ApprovalOutcome,
    approve_direct,
    set_scope_set,
    suspend_application,
    unsuspend_application,
    withdraw_direct,
)
from apps.partners.models import PartnerApplication
from apps.partners.scopes import ScopeSet
from apps.partners.tests.factories import (
    PartnerApplicationFactory,
    approve,
    approved_application,
    reviewable_application,
    reviewer,
)

pytestmark = pytest.mark.django_db

REASON = "Made-up review reason."


def _stored(application: PartnerApplication) -> PartnerApplication:
    return PartnerApplication.objects.get(pk=application.pk)


def _reviewed() -> PartnerApplication:
    """An application that meets every approval rule, approved by two
    moderators for direct submission."""
    application = approve(reviewable_application(ScopeSet.SUBMITTER))
    for _ in range(2):
        approve_direct(application, actor=reviewer(), reason=REASON)
    return application


def _end_trial(application: PartnerApplication) -> datetime:
    ended = timezone.now()
    application.direct_trial_ended_at = ended
    application.save(update_fields=["direct_trial_ended_at"])
    return ended


def test_an_application_without_a_direct_approval_is_not_in_a_trial() -> None:
    assert not approved_application().in_direct_trial


def test_a_direct_approval_starts_a_trial() -> None:
    application = _reviewed()

    assert application.direct_trial_ended_at is None
    assert application.in_direct_trial
    assert _stored(application).in_direct_trial


def test_an_ended_trial_is_over() -> None:
    application = direct_application()
    _end_trial(application)

    assert not _stored(application).in_direct_trial


def test_a_trial_end_needs_a_direct_approval() -> None:
    application = approved_application()

    with (
        transaction.atomic(),
        pytest.raises(
            IntegrityError, match="partners_application_direct_trial_needs_direct"
        ),
    ):
        _end_trial(application)


def test_a_new_application_cannot_start_with_an_ended_trial() -> None:
    with pytest.raises(ValueError, match="starts unapproved"):
        PartnerApplicationFactory.create(direct_trial_ended_at=timezone.now())


def test_a_full_save_never_writes_the_trial_end() -> None:
    application = direct_application()
    stale = _stored(application)
    ended = _end_trial(application)

    stale.name = "Made-up Renamed App"
    stale.save()

    assert _stored(application).direct_trial_ended_at == ended


@pytest.mark.parametrize("over", [False, True], ids=["in_trial", "ended"])
def test_a_suspension_keeps_the_trial_state(over: bool) -> None:
    application = _reviewed()
    ended = _end_trial(application) if over else None

    suspend_application(application, actor=reviewer(), reason=REASON)
    assert _stored(application).direct_trial_ended_at == ended
    unsuspend_application(application, actor=reviewer(), reason=REASON)

    stored = _stored(application)
    assert stored.direct_trial_ended_at == ended
    assert stored.in_direct_trial is not over


def _withdraw(application: PartnerApplication) -> None:
    withdraw_direct(application, actor=reviewer(), reason=REASON)


def _narrow(application: PartnerApplication) -> None:
    set_scope_set(
        application, actor=reviewer(), scope_set=ScopeSet.READ_ONLY, reason=REASON
    )


@pytest.mark.parametrize(
    ("clear", "action"),
    [
        (_withdraw, AuditAction.OAUTH_APP_DIRECT_WITHDRAW),
        (_narrow, AuditAction.OAUTH_APP_SCOPE_SET),
    ],
    ids=["withdrawn", "narrowed"],
)
def test_ending_the_approval_clears_the_trial_and_a_new_one_starts_it_again(
    clear: Callable[[PartnerApplication], None], action: str
) -> None:
    application = _reviewed()
    _end_trial(application)

    clear(application)

    assert application.direct_trial_ended_at is None
    assert _stored(application).direct_trial_ended_at is None
    event = AuditEvent.objects.get(action=action)
    assert event.before is not None
    assert event.after is not None
    assert event.before["direct_trial_ended_at"] is not None
    assert event.after["direct_trial_ended_at"] is None

    # A widened set again needs production approval; give it directly.
    approve(application)
    approve_direct(application, actor=reviewer(), reason=REASON)
    outcome = approve_direct(application, actor=reviewer(), reason=REASON)

    assert outcome is ApprovalOutcome.APPROVED
    assert _stored(application).in_direct_trial
