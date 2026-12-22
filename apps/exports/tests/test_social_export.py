"""The data export lists the Account's connected provider accounts
(#176, ADR 0151). Made-up data only."""

import pytest
from allauth.socialaccount.models import SocialAccount

from apps.accounts.tests.factories import UserFactory
from apps.exports.builder import build_export

pytestmark = pytest.mark.django_db


def test_the_section_is_empty_without_a_provider_account() -> None:
    assert build_export(UserFactory.create()).connected_providers == []


def test_the_section_lists_only_the_accounts_own() -> None:
    account = UserFactory.create()
    social = SocialAccount.objects.create(user=account, provider="dummy", uid="31")
    SocialAccount.objects.create(user=UserFactory.create(), provider="dummy", uid="32")

    section = build_export(account).connected_providers

    assert [item.model_dump() for item in section] == [
        {"provider": "dummy", "uid": "31", "connected_at": social.date_joined}
    ]
