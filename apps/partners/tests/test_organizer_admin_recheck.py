"""The owner's admin membership of the owning Organizer is checked again
(#430, the owner's decision of 2026-12-01 on PR #448).

An owner who is no longer an admin of the owning Organizer (removed,
demoted, deactivated, without MFA, or in a New Member Hold) cannot
request production access, and the application cannot be approved or
unsuspended for it. A platform has no owning Organizer and is not
affected. Made-up data only.
"""

from datetime import timedelta
from typing import Any

import pytest
from django.contrib import admin
from django.utils import timezone

from apps.accounts.tests.factories import UserFactory
from apps.clubs.models import MemberRole, OrganizerMember
from apps.clubs.tests.factories import verified_organizer
from apps.partners.approval import (
    OWNER_NOT_ORGANIZER_ADMIN,
    ApprovalRefused,
    approval_problem,
    approve_application,
    suspend_application,
    unsuspend_application,
)
from apps.partners.models import PartnerApplication
from apps.partners.registration import (
    NOT_ORGANIZER_ADMIN,
    Conflict,
    request_production_access,
)
from apps.partners.scopes import ScopeSet
from apps.partners.tests.factories import (
    open_request,
    reviewable_application,
    reviewer,
)

pytestmark = pytest.mark.django_db

REASON = "Made-up review reason."


def _owned(*, request_open: bool = True) -> PartnerApplication:
    application = reviewable_application(
        ScopeSet.READ_ONLY,
        organizer=verified_organizer(),
        user=UserFactory.create(mfa=True),
    )
    if not request_open:
        PartnerApplication.objects.filter(pk=application.pk).update(
            production_requested_at=None
        )
    return PartnerApplication.objects.get(pk=application.pk)


def _membership(application: PartnerApplication) -> Any:
    assert application.organizer_id is not None
    assert application.user_id is not None
    return OrganizerMember.objects.filter(
        organizer_id=application.organizer_id, account_id=application.user_id
    )


def _removed(application: PartnerApplication) -> None:
    _membership(application).delete()


def _demoted(application: PartnerApplication) -> None:
    _membership(application).update(role=MemberRole.MATCH_MANAGER)


def _held(application: PartnerApplication) -> None:
    _membership(application).update(hold_ends_at=timezone.now() + timedelta(hours=1))


CHANGES = [_removed, _demoted, _held]


def test_a_reviewable_owned_application_has_an_admin_owner() -> None:
    application = _owned()

    membership = _membership(application).get()
    assert membership.role == MemberRole.ADMIN
    assert approval_problem(application, ScopeSet.READ_ONLY) is None


@pytest.mark.parametrize("change", CHANGES)
def test_the_request_is_refused_for_an_owner_no_longer_admin(change: Any) -> None:
    application = _owned(request_open=False)
    change(application)
    owner = application.user
    assert owner is not None

    with pytest.raises(Conflict) as raised:
        request_production_access(
            actor=owner, client_id=application.client_id, requested_scope_set=None
        )

    assert str(raised.value) == NOT_ORGANIZER_ADMIN
    assert (
        PartnerApplication.objects.get(pk=application.pk).production_requested_at
        is None
    )


def test_the_request_still_opens_for_an_admin_owner() -> None:
    application = _owned(request_open=False)
    owner = application.user
    assert owner is not None

    assert request_production_access(
        actor=owner, client_id=application.client_id, requested_scope_set=None
    )


@pytest.mark.parametrize("change", CHANGES)
def test_approval_is_refused_for_an_owner_no_longer_admin(change: Any) -> None:
    application = _owned()
    change(application)

    assert (
        approval_problem(application, ScopeSet.READ_ONLY) == OWNER_NOT_ORGANIZER_ADMIN
    )
    with pytest.raises(ApprovalRefused) as raised:
        approve_application(
            application, actor=reviewer(), scope_set=ScopeSet.READ_ONLY, reason=REASON
        )

    assert str(raised.value) == OWNER_NOT_ORGANIZER_ADMIN
    assert PartnerApplication.objects.get(pk=application.pk).approved_at is None


def test_a_widening_is_refused_for_an_owner_no_longer_admin() -> None:
    application = _owned()
    approve_application(
        application, actor=reviewer(), scope_set=ScopeSet.READ_ONLY, reason=REASON
    )
    PartnerApplication.objects.filter(pk=application.pk).update(
        requested_scope_set=ScopeSet.SUBMITTER
    )
    open_request(PartnerApplication.objects.get(pk=application.pk))
    _removed(application)

    with pytest.raises(ApprovalRefused, match="no longer an admin"):
        approve_application(
            PartnerApplication.objects.get(pk=application.pk),
            actor=reviewer(),
            scope_set=ScopeSet.SUBMITTER,
            reason=REASON,
        )


def test_unsuspend_is_refused_for_an_owner_no_longer_admin() -> None:
    application = _owned()
    approve_application(
        application, actor=reviewer(), scope_set=ScopeSet.READ_ONLY, reason=REASON
    )
    suspend_application(application, actor=reviewer(), reason=REASON)
    _demoted(application)

    with pytest.raises(ApprovalRefused) as raised:
        unsuspend_application(application, actor=reviewer(), reason=REASON)

    assert str(raised.value) == OWNER_NOT_ORGANIZER_ADMIN
    assert PartnerApplication.objects.get(pk=application.pk).suspended_at is not None


def test_the_admin_check_line_shows_it() -> None:
    application = _owned()
    _removed(application)
    model_admin: Any = admin.site._registry[PartnerApplication]

    line = model_admin.approval_check(PartnerApplication.objects.get(pk=application.pk))

    assert line == OWNER_NOT_ORGANIZER_ADMIN


def test_a_platform_is_not_affected() -> None:
    platform = reviewable_application(ScopeSet.READ_ONLY)

    assert approval_problem(platform, ScopeSet.READ_ONLY) is None
