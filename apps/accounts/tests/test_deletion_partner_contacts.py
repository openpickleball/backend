"""Account deletion clears the personal data on the Account's Partner
Applications (issue #29, ADR 0048): the security contact address and the
purpose. The application itself is kept. Made-up data only."""

import pytest

from apps.accounts.deletion import delete_account
from apps.accounts.tests.factories import UserFactory
from apps.partners.models import PartnerApplication
from apps.partners.tests.factories import PartnerApplicationFactory

pytestmark = pytest.mark.django_db


def test_deletion_clears_the_contact_and_purpose_of_owned_applications() -> None:
    account = UserFactory.create()
    owned = [
        PartnerApplicationFactory.create(
            user=account,
            security_contact_email=f"security{n}@example.com",
            purpose="Made-up results sync for a made-up league.",
        )
        for n in range(2)
    ]
    other = PartnerApplicationFactory.create(
        user=UserFactory.create(),
        security_contact_email="other@example.com",
        purpose="Made-up other purpose.",
    )

    delete_account(account, actor=account)

    for application in owned:
        stored = PartnerApplication.objects.get(pk=application.pk)
        assert stored.security_contact_email == ""
        assert stored.purpose == ""
        assert stored.user_id == account.pk
    untouched = PartnerApplication.objects.get(pk=other.pk)
    assert untouched.security_contact_email == "other@example.com"
    assert untouched.purpose == "Made-up other purpose."
