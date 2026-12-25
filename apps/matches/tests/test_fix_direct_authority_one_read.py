"""has_direct_authority decides in one read (issue #554).

Reading approval and the direct approval in two queries let a
suspension that committed between them answer True. One filtered query
holds every condition, so the answer comes from one snapshot of the row.
Made-up data only.
"""

from typing import Any

import pytest
from django.utils import timezone

from apps.accounts.tests.factories import UserFactory
from apps.matches.permissions import has_direct_authority
from apps.partners.scopes import ScopeSet
from apps.partners.tests.factories import approved_application

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("direct", [True, False])
def test_it_reads_the_application_once(
    django_assert_num_queries: Any, direct: bool
) -> None:
    application = approved_application(ScopeSet.SUBMITTER)
    if direct:
        application.direct_approved_at = timezone.now()
        application.direct_approved_by = UserFactory.create()
        application.save(update_fields=["direct_approved_at", "direct_approved_by"])

    with django_assert_num_queries(1):
        assert has_direct_authority(application) is direct
