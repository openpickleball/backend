"""The admin's Approval check line on an approved application (#430).

With no production access request open, an approved application is not
a problem: the line says so plainly, not "The owner has not asked".
An unapproved application with no request keeps the request rule's text.
Made-up data only.
"""

import pytest
from django.contrib import admin

from apps.clubs.tests.factories import verified_organizer
from apps.partners.admin import APPROVED_NO_REQUEST
from apps.partners.approval import NO_REQUEST, approve_application
from apps.partners.models import PartnerApplication
from apps.partners.scopes import ScopeSet
from apps.partners.tests.factories import reviewable_application, reviewer

pytestmark = pytest.mark.django_db


def _check(application: PartnerApplication) -> str:
    model_admin = admin.site._registry[PartnerApplication]
    stored = PartnerApplication.objects.get(pk=application.pk)
    return str(model_admin.approval_check(stored))  # type: ignore[attr-defined]


def test_an_approved_application_with_no_request_reads_plainly() -> None:
    application = reviewable_application(organizer=verified_organizer())
    approve_application(
        application,
        actor=reviewer(),
        scope_set=ScopeSet.SUBMITTER,
        reason="Made-up review reason.",
    )

    assert _check(application) == APPROVED_NO_REQUEST
    assert APPROVED_NO_REQUEST == "Approved. No production access request is open."


def test_an_unapproved_application_with_no_request_keeps_the_rule() -> None:
    application = reviewable_application(organizer=verified_organizer())
    PartnerApplication.objects.filter(pk=application.pk).update(
        production_requested_at=None
    )

    assert _check(application) == NO_REQUEST
