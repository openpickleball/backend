"""An approved app keeps direct authority when an approval-time rule
fails later, so the check line must not call it "not in force" (#554).

The owner's decision: the owner, Organizer, and name rules are checked
only when moderators approve, as for production approval; the approval
stays in force. The line reads "Approved. Would not be approved today:"
with the rule. Made-up data only.
"""

from typing import Any

import pytest
from allauth.mfa.models import Authenticator
from django.contrib import admin

from apps.clubs.models import Organizer
from apps.clubs.tests.factories import verified_organizer
from apps.matches.permissions import has_direct_authority
from apps.partners.admin import DIRECT_NAME_REMINDER, PartnerApplicationAdmin
from apps.partners.approval import (
    DIRECT_NO_NAME,
    ORGANIZER_NOT_VERIFIED,
    OWNER_NOT_ORGANIZER_ADMIN,
    OWNER_PROBLEM,
    approve_direct,
)
from apps.partners.models import PartnerApplication
from apps.partners.scopes import ScopeSet
from apps.partners.tests.factories import approve, reviewable_application, reviewer

pytestmark = pytest.mark.django_db

REASON = "Made-up direct submission review reason."
TODAY = "Approved. Would not be approved today:"


def _directly_approved() -> PartnerApplication:
    application = reviewable_application(organizer=verified_organizer())
    application.production_requested_at = None
    application.save(update_fields=["production_requested_at"])
    approve(application, ScopeSet.SUBMITTER)
    approve_direct(application, actor=reviewer(), reason=REASON)
    approve_direct(application, actor=reviewer(), reason=REASON)
    return application


def _line(application: PartnerApplication) -> str:
    model_admin = admin.site._registry[PartnerApplication]
    assert isinstance(model_admin, PartnerApplicationAdmin)
    return model_admin.direct_check(PartnerApplication.objects.get(pk=application.pk))


def _deactivate_owner(application: PartnerApplication) -> None:
    owner = application.user
    assert owner is not None
    type(owner).objects.filter(pk=owner.pk).update(is_active=False)


def _drop_owner_mfa(application: PartnerApplication) -> None:
    Authenticator.objects.filter(user_id=application.user_id).delete()


def _unverify(application: PartnerApplication) -> None:
    assert application.organizer_id is not None
    Organizer.objects.filter(pk=application.organizer_id).update(
        verified_at=None, verified_by=None
    )


def _owner_leaves(application: PartnerApplication) -> None:
    application.organizer.members.filter(account_id=application.user_id).delete()  # type: ignore[union-attr]


def _blank_name(application: PartnerApplication) -> None:
    PartnerApplication.objects.filter(pk=application.pk).update(name="  ")


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        (_deactivate_owner, OWNER_PROBLEM),
        (_drop_owner_mfa, OWNER_PROBLEM),
        (_unverify, ORGANIZER_NOT_VERIFIED),
        (_owner_leaves, OWNER_NOT_ORGANIZER_ADMIN),
        (_blank_name, DIRECT_NO_NAME),
    ],
)
def test_an_approval_time_rule_does_not_end_the_approval(
    change: Any, problem: str
) -> None:
    application = _directly_approved()
    change(application)

    assert has_direct_authority(application) is True
    assert _line(application) == f"{TODAY} {problem} {DIRECT_NAME_REMINDER}"
