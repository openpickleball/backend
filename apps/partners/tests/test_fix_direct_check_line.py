"""The admin's direct submission check line tells the truth (issue #554).

"Approved." must not show for an approval that is not in force (a
suspended, revoked, or read-only application), and "First approval
recorded" must not show when the rules now fail or the first moderator
no longer counts. Every state keeps the fixed name reminder. Made-up
data only.
"""

from typing import Any

import pytest
from allauth.mfa.models import Authenticator
from django.contrib import admin

from apps.clubs.tests.factories import verified_organizer
from apps.partners.admin import DIRECT_NAME_REMINDER, PartnerApplicationAdmin
from apps.partners.approval import (
    DIRECT_FIRST_STALE,
    DIRECT_NEEDS_MATCHES_WRITE,
    OWNER_PROBLEM,
    REVOKED,
    SUSPENDED,
    approve_direct,
    revoke_application,
    suspend_application,
)
from apps.partners.models import PartnerApplication
from apps.partners.scopes import ScopeSet
from apps.partners.tests.factories import approve, reviewable_application, reviewer

pytestmark = pytest.mark.django_db

REASON = "Made-up direct submission review reason."


def _approved(**kwargs: Any) -> PartnerApplication:
    application = reviewable_application(**kwargs)
    application.production_requested_at = None
    application.save(update_fields=["production_requested_at"])
    return approve(application, ScopeSet.SUBMITTER)


def _line(application: PartnerApplication) -> str:
    model_admin = admin.site._registry[PartnerApplication]
    assert isinstance(model_admin, PartnerApplicationAdmin)
    return model_admin.direct_check(PartnerApplication.objects.get(pk=application.pk))


def _directly_approved() -> PartnerApplication:
    application = _approved(organizer=verified_organizer())
    approve_direct(application, actor=reviewer(), reason=REASON)
    approve_direct(application, actor=reviewer(), reason=REASON)
    return application


def test_a_suspended_approval_is_not_in_force() -> None:
    application = _directly_approved()
    suspend_application(application, actor=reviewer(), reason=REASON)

    assert _line(application) == (
        f"Approved, not in force: {SUSPENDED} {DIRECT_NAME_REMINDER}"
    )


def test_a_revoked_approval_is_not_in_force() -> None:
    application = _directly_approved()
    revoke_application(application, actor=reviewer(), reason=REASON)

    assert _line(application) == (
        f"Approved, not in force: {REVOKED} {DIRECT_NAME_REMINDER}"
    )


def test_an_approval_without_matches_write_is_not_in_force() -> None:
    application = _directly_approved()
    # A raw write, as no service leaves this state: only the line's
    # wording is under test.
    application.scope_set = ScopeSet.READ_ONLY
    application.save(update_fields=["scope_set"])

    assert _line(application) == (
        f"Approved, not in force: {DIRECT_NEEDS_MATCHES_WRITE} {DIRECT_NAME_REMINDER}"
    )


def test_a_pending_first_approval_shows_a_failing_rule() -> None:
    application = _approved()
    approve_direct(application, actor=reviewer(), reason=REASON)
    assert application.user_id is not None
    Authenticator.objects.filter(user_id=application.user_id).delete()

    assert _line(application) == f"{OWNER_PROBLEM} {DIRECT_NAME_REMINDER}"


def test_a_pending_first_approval_by_a_stale_moderator_says_so() -> None:
    application = _approved()
    moderator = reviewer()
    approve_direct(application, actor=moderator, reason=REASON)
    type(moderator).objects.filter(pk=moderator.pk).update(is_active=False)

    assert _line(application) == f"{DIRECT_FIRST_STALE} {DIRECT_NAME_REMINDER}"
