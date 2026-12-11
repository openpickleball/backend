"""A blank name is never approved for direct submission (issue #554).

The name is shown on the application's direct matches and becomes
read-only once a direct approval exists, so an empty or whitespace-only
name must be refused before any approval. Made-up data only.
"""

import pytest

from apps.partners.approval import ApprovalRefused, approve_direct, direct_problem
from apps.partners.models import PartnerApplication
from apps.partners.scopes import ScopeSet
from apps.partners.tests.factories import approve, reviewable_application, reviewer

pytestmark = pytest.mark.django_db

REASON = "Made-up direct submission review reason."


def _named(name: str) -> PartnerApplication:
    application = reviewable_application()
    application.production_requested_at = None
    application.name = name
    application.save(update_fields=["production_requested_at", "name"])
    return approve(application, ScopeSet.SUBMITTER)


@pytest.mark.parametrize("name", ["", "   ", "\t\n"])
def test_a_blank_name_is_a_direct_problem(name: str) -> None:
    problem = direct_problem(_named(name))

    assert problem is not None
    assert "name" in problem


@pytest.mark.parametrize("name", ["", "   "])
def test_a_blank_name_is_not_approved(name: str) -> None:
    application = _named(name)

    with pytest.raises(ApprovalRefused, match="name"):
        approve_direct(application, actor=reviewer(), reason=REASON)

    assert (
        PartnerApplication.objects.get(pk=application.pk).direct_first_approved_at
        is None
    )
