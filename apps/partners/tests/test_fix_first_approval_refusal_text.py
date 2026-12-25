"""A refused second approval says how the review starts again (#430).

A rejection closes the production access request, so "reject, then
approve again" fails: the owner must ask again first. The refusal for a
second approval naming another Scope Set says so. Made-up data only.
"""

import pytest

from apps.partners.approval import ApprovalRefused, approve_application
from apps.partners.scopes import ScopeSet
from apps.partners.tests.factories import reviewable_application, reviewer

pytestmark = pytest.mark.django_db

REASON = "Made-up review reason."


def test_a_second_approval_with_another_set_says_the_owner_asks_again() -> None:
    platform = reviewable_application()
    approve_application(
        platform, actor=reviewer(), scope_set=ScopeSet.SUBMITTER, reason=REASON
    )

    with pytest.raises(ApprovalRefused) as refused:
        approve_application(
            platform, actor=reviewer(), scope_set=ScopeSet.READ_ONLY, reason=REASON
        )

    text = str(refused.value)
    assert text.startswith("The second approval must name the same Scope Set")
    assert "closes the request" in text
    assert "owner asks again" in text
    assert "approve again" not in text
