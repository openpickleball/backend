"""Account deletion removes notifications and push subscriptions (#369,
ADR 0075 item 4), from a kept Account row too. Made-up data only."""

import pytest

from apps.accounts.deletion import delete_account
from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.matches.models import Team
from apps.matches.tests.factories import MatchFactory
from apps.notifications.models import (
    Notification,
    NotificationKind,
    PushSubscription,
    endpoint_hash,
)
from apps.notifications.services import notify
from apps.partners.tests.factories import PartnerApplicationFactory
from apps.players.tests.factories import PlayerFactory
from apps.ratings.tests.builders import saved_match

pytestmark = pytest.mark.django_db


def _rows(account: User, endpoint: str) -> None:
    notify(account, NotificationKind.MATCH_HELD, matches=[MatchFactory.create()])
    PushSubscription.objects.create(
        account=account,
        endpoint=endpoint,
        endpoint_hash=endpoint_hash(endpoint),
        p256dh="made-up",
        auth="made-up",
    )


def test_a_kept_account_loses_its_notifications_and_subscriptions() -> None:
    player = PlayerFactory.create()
    others = [PlayerFactory.create() for _ in range(3)]
    saved_match(players={Team.A: [player, others[0]], Team.B: others[1:]})
    account = player.account
    other = UserFactory.create()
    _rows(account, "https://fcm.googleapis.com/fcm/send/made-up-mine")
    _rows(other, "https://fcm.googleapis.com/fcm/send/made-up-theirs")

    result = delete_account(account, actor=account)

    assert result.account_kept is True
    assert not Notification.objects.filter(account_id=account.pk).exists()
    assert not PushSubscription.objects.filter(account_id=account.pk).exists()
    assert Notification.objects.filter(account=other).count() == 1
    assert PushSubscription.objects.filter(account=other).count() == 1


def test_a_hard_deleted_account_loses_them_too() -> None:
    account = UserFactory.create()
    _rows(account, "https://fcm.googleapis.com/fcm/send/made-up-mine")
    pk = account.pk

    result = delete_account(account, actor=account)

    assert result.account_kept is False
    assert not Notification.objects.filter(account_id=pk).exists()
    assert not PushSubscription.objects.filter(account_id=pk).exists()


def test_an_account_kept_for_its_application_loses_them() -> None:
    account = UserFactory.create()
    PartnerApplicationFactory.create(user=account)
    _rows(account, "https://fcm.googleapis.com/fcm/send/made-up-mine")

    assert delete_account(account, actor=account).account_kept is True

    assert not Notification.objects.filter(account_id=account.pk).exists()
    assert not PushSubscription.objects.filter(account_id=account.pk).exists()
