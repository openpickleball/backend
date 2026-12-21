"""Account deletion deletes the Account's provider accounts (#176, ADR
0151), whether the Account is hard-deleted or kept, cleared, so a kept
Account never signs in again through a provider. Made-up data only.
"""

import pytest
from allauth.socialaccount.models import SocialAccount
from django.contrib.auth import get_user_model

from apps.accounts.deletion import delete_account
from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction
from apps.partners.tests.factories import PartnerApplicationFactory

pytestmark = pytest.mark.django_db


def _connect(account: object, uid: str = "8181") -> None:
    SocialAccount.objects.create(user=account, provider="dummy", uid=uid)


def test_a_hard_deleted_account_loses_its_provider_accounts() -> None:
    account = UserFactory.create()
    _connect(account)
    pk = account.pk

    result = delete_account(account, actor=account)

    assert result.account_kept is False
    assert not get_user_model().objects.filter(pk=pk).exists()
    assert not SocialAccount.objects.exists()


def test_a_kept_account_loses_its_provider_accounts() -> None:
    account = UserFactory.create()
    PartnerApplicationFactory.create(user=account)
    _connect(account)

    result = delete_account(account, actor=account)

    assert result.account_kept is True
    assert not SocialAccount.objects.filter(user=account).exists()


def test_an_under_13_removal_deletes_them() -> None:
    account = UserFactory.create()
    PartnerApplicationFactory.create(user=account)
    _connect(account)

    delete_account(
        account,
        actor=UserFactory.create(),
        action=AuditAction.PLAYER_UNDERAGE_REMOVE,
    )

    assert not SocialAccount.objects.filter(user=account).exists()


def test_another_accounts_provider_account_stays() -> None:
    account, other = UserFactory.create(), UserFactory.create()
    _connect(account, "1")
    _connect(other, "2")

    delete_account(account, actor=account)

    assert SocialAccount.objects.filter(user=other).exists()
