"""A new application cannot start out of the sandbox (#430).

Only a completed approval sets ``is_sandbox`` to False, and Account
deletion reads that as "ever approved", so a row inserted with
``is_sandbox=False`` (a shell, a fixture) would keep a name it should
lose. A new application must start in the sandbox, as it must start
unapproved. Made-up data only.
"""

import pytest

from apps.partners.models import PartnerApplication
from apps.partners.tests.factories import PartnerApplicationFactory

pytestmark = pytest.mark.django_db


def test_a_new_application_out_of_the_sandbox_is_refused() -> None:
    with pytest.raises(ValueError, match="starts unapproved"):
        PartnerApplicationFactory.create(is_sandbox=False)

    assert not PartnerApplication.objects.exists()


def test_an_existing_one_is_taken_out_through_update_fields() -> None:
    application = PartnerApplicationFactory.create()
    application.is_sandbox = False
    application.save(update_fields=["is_sandbox"])

    assert PartnerApplication.objects.get(pk=application.pk).is_sandbox is False
