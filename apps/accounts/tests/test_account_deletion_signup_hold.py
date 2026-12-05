"""Account deletion deletes the stored signup hold (#476, ADR 0093).

The row is deleted in the deletion's transaction, whether the Account is
hard-deleted or kept, cleared. Made-up data only.
"""

import pytest
from django.contrib.auth import get_user_model

from apps.accounts.deletion import delete_account
from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction
from apps.partners.tests.factories import PartnerApplicationFactory
from apps.players.models import SignupHold
from apps.players.signup import SignupDetails, store_signup_hold

pytestmark = pytest.mark.django_db

DETAILS = SignupDetails(
    birth_year=1991,
    birth_month=8,
    gender_division="mens",
    first_name="Made",
    last_name="Upperson",
    city="",
    region="",
)


def test_a_hard_deleted_account_loses_its_row() -> None:
    account = UserFactory.create()
    store_signup_hold(account, DETAILS)
    pk = account.pk

    result = delete_account(account, actor=account)

    assert result.account_kept is False
    assert not get_user_model().objects.filter(pk=pk).exists()
    assert not SignupHold.objects.exists()


def test_a_kept_account_loses_its_row() -> None:
    account = UserFactory.create()
    PartnerApplicationFactory.create(user=account)
    store_signup_hold(account, DETAILS)

    result = delete_account(account, actor=account)

    assert result.account_kept is True
    assert get_user_model().objects.filter(pk=account.pk).exists()
    assert not SignupHold.objects.filter(account=account).exists()


def test_an_under_13_removal_deletes_the_row() -> None:
    account = UserFactory.create()
    PartnerApplicationFactory.create(user=account)
    store_signup_hold(account, DETAILS)
    moderator = UserFactory.create()

    delete_account(account, actor=moderator, action=AuditAction.PLAYER_UNDERAGE_REMOVE)

    assert not SignupHold.objects.filter(account=account).exists()


def test_another_accounts_row_stays() -> None:
    account, other = UserFactory.create(), UserFactory.create()
    store_signup_hold(account, DETAILS)
    store_signup_hold(other, DETAILS)

    delete_account(account, actor=account)

    assert SignupHold.objects.filter(account=other).exists()
