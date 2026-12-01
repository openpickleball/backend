"""A stale full save never writes ``is_sandbox`` back (issue #29).

Approval sets ``is_sandbox`` to False, and an owner of a non-sandbox
application must have MFA. An instance loaded before approval and saved
after must not turn the application back into a sandbox one. Made-up
data only.
"""

import pytest

from apps.clubs.tests.factories import verified_organizer
from apps.partners.approval import approve_application
from apps.partners.models import PartnerApplication
from apps.partners.scopes import ScopeSet
from apps.partners.tests.factories import reviewable_application, reviewer

pytestmark = pytest.mark.django_db


def test_a_stale_full_save_keeps_the_application_out_of_the_sandbox() -> None:
    application = reviewable_application(organizer=verified_organizer())
    stale = PartnerApplication.objects.get(pk=application.pk)
    assert stale.is_sandbox is True
    approve_application(
        application,
        actor=reviewer(),
        scope_set=ScopeSet.SUBMITTER,
        reason="Made-up review reason.",
    )

    stale.name = "Made-up Renamed App"
    stale.save()

    stored = PartnerApplication.objects.get(pk=application.pk)
    assert stored.is_sandbox is False
    assert stored.name == "Made-up Renamed App"
