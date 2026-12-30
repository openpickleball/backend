"""Finding the kept rows of deleted Accounts in the database (#815). Made-up
data only."""

import pytest

from apps.accounts.deleted import (
    DELETED_EMAIL_DOMAIN,
    is_deleted_account,
    is_deleted_email,
)
from apps.accounts.deletion import delete_account
from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.partners.tests.factories import PartnerApplicationFactory

pytestmark = pytest.mark.django_db


def test_the_query_agrees_with_the_check_of_one_account() -> None:
    owner = UserFactory.create()
    PartnerApplicationFactory.create(user=owner)
    assert delete_account(owner, actor=owner).account_kept
    # Each part of the rule alone is no deleted Account.
    for active in (True, False):
        for email in (
            f"deleted-made-up-{active}@{DELETED_EMAIL_DOMAIN}",
            f"made-up-{active}@{DELETED_EMAIL_DOMAIN}",
            f"deleted-made-up-{active}@example.com",
        ):
            # A placeholder address is refused elsewhere, so written raw.
            made = UserFactory.create()
            User.objects.filter(pk=made.pk).update(email=email, is_active=active)

    found = set(User.objects.filter(is_deleted_account()))

    assert found == {
        account
        for account in User.objects.all()
        if not account.is_active and is_deleted_email(account.email)
    }
    assert len(found) == 2
    assert owner in found
