"""Account deletion deletes the Account's waiting digest entries (#37,
ADR 0127).

The rows tie the Account to match events until the digest is sent, so
they go in the deletion's transaction, also when the Account row is
kept, cleared. Other Accounts' entries stay. Made-up data only.
"""

import pytest

from apps.accounts.deletion import delete_account
from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.matches.models import NoticeDigestEntry, NoticeKind, Team
from apps.matches.tests.factories import MatchFactory
from apps.partners.tests.factories import PartnerApplicationFactory

pytestmark = pytest.mark.django_db


def _entry(account: User) -> NoticeDigestEntry:
    return NoticeDigestEntry.objects.create(
        account=account,
        kind=NoticeKind.MATCH_RECORDED,
        match=MatchFactory.create(),
        team=Team.A,
    )


def test_a_hard_deleted_account_loses_its_entries() -> None:
    account = UserFactory.create()
    _entry(account)

    result = delete_account(account, actor=account)

    assert result.account_kept is False
    assert not NoticeDigestEntry.objects.exists()


def test_a_kept_account_loses_its_entries_and_others_stay() -> None:
    account = UserFactory.create()
    PartnerApplicationFactory.create(user=account)
    _entry(account)
    other = _entry(UserFactory.create())

    result = delete_account(account, actor=account)

    assert result.account_kept is True
    assert list(NoticeDigestEntry.objects.all()) == [other]
