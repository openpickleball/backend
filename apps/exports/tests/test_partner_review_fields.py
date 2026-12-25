"""The data export lists an application's registration and review state
(issue #29), never who reviewed it. Made-up data only."""

import json
from typing import Any

import pytest

from apps.accounts.tests.factories import UserFactory
from apps.clubs.tests.factories import verified_organizer
from apps.exports.builder import build_export
from apps.partners.approval import approve_application, suspend_application
from apps.partners.scopes import ScopeSet
from apps.partners.tests.factories import reviewable_application, reviewer

pytestmark = pytest.mark.django_db

REASON = "Made-up review reason."


def _applications(account: Any) -> list[dict[str, Any]]:
    data: dict[str, Any] = json.loads(build_export(account).model_dump_json())
    applications: list[dict[str, Any]] = data["partner_applications"]
    return applications


def test_the_review_state_is_exported() -> None:
    owner = UserFactory.create(mfa=True)
    application = reviewable_application(
        organizer=verified_organizer(),
        user=owner,
        purpose="Made-up league results sync.",
    )
    moderator = reviewer()
    approve_application(
        application, actor=moderator, scope_set=ScopeSet.READ_ONLY, reason=REASON
    )
    suspend_application(application, actor=reviewer(), reason=REASON)

    (entry,) = _applications(owner)

    assert entry["purpose"] == "Made-up league results sync."
    assert entry["security_contact_email"] == application.security_contact_email
    assert entry["requested_scope_set"] == ScopeSet.SUBMITTER
    assert entry["scope_set"] == ScopeSet.READ_ONLY
    assert entry["sharing_rules_accepted_at"] is not None
    assert entry["suspended_at"] is not None
    assert entry["revoked_at"] is None
    assert not {
        "approved_by",
        "first_approved_by",
        "first_approved_at",
        "first_approved_scope_set",
    } & set(entry)
    assert moderator.email not in json.dumps(entry)
