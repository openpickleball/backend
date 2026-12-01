"""A push whose host fails to resolve is retried (#369, ADR 0075 item 8).

The outbound client reports a resolver failure as ``DestinationRefused``
with reason ``dns``. That is a network error that may pass, so the push
is retried; a refused address, host, scheme, or port is still dropped.
Made-up endpoints only, through the fake push service.
"""

from collections.abc import Iterator

import pytest

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.matches.tests.factories import MatchFactory
from apps.notifications import tasks
from apps.notifications.models import NotificationKind, PushSubscription
from apps.notifications.services import notify
from apps.notifications.tests.push_service import FakePushService
from apps.notifications.tests.test_push import Device
from apps.outbound_http.client import DestinationRefused, RefusalReason
from config.celery import app as celery_app

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def eager_retries() -> Iterator[None]:
    before = celery_app.conf.task_eager_propagates
    celery_app.conf.task_eager_propagates = False
    yield
    celery_app.conf.task_eager_propagates = before


def _send_one(account: User) -> None:
    tasks.send_push(
        notify(account, NotificationKind.MATCH_HELD, matches=[MatchFactory.create()])
    )


def test_a_dns_failure_is_retried(push_service: FakePushService) -> None:
    account = UserFactory.create()
    Device().subscribe(account)
    push_service.answers = [DestinationRefused(RefusalReason.DNS), 201]

    _send_one(account)

    assert len(push_service.sent) == 2
    assert PushSubscription.objects.exists()


@pytest.mark.parametrize(
    "reason",
    [
        RefusalReason.ADDRESS,
        RefusalReason.HOST,
        RefusalReason.SCHEME,
        RefusalReason.PORT,
    ],
)
def test_another_refusal_is_dropped(
    push_service: FakePushService, reason: RefusalReason
) -> None:
    account = UserFactory.create()
    Device().subscribe(account)
    push_service.answers = [DestinationRefused(reason), 201]

    _send_one(account)

    assert len(push_service.sent) == 1
    assert PushSubscription.objects.exists()
