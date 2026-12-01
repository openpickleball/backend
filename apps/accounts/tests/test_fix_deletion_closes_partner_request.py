"""Account deletion closes the owner's production access requests (#430).

A deleted owner can no longer ask for production access, so an open
request must leave the moderators' queue with the rest of the owner's
data. Made-up data only.
"""

import pytest

from apps.accounts.deletion import delete_account
from apps.accounts.tests.factories import UserFactory
from apps.partners.models import PartnerApplication
from apps.partners.tests.factories import PartnerApplicationFactory, open_request

pytestmark = pytest.mark.django_db


def test_deletion_closes_an_open_request() -> None:
    account = UserFactory.create()
    owned = open_request(PartnerApplicationFactory.create(user=account))
    other = open_request(PartnerApplicationFactory.create(user=UserFactory.create()))

    delete_account(account, actor=account)

    assert PartnerApplication.objects.get(pk=owned.pk).production_requested_at is None
    assert PartnerApplication.objects.get(pk=other.pk).production_requested_at
