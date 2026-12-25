"""A push never reaches another Account's device (#369, ADR 0075).

The same browser registering for a second Account takes its row over.
A push queued or retried for the first Account must then not be sent to
that row, and a 404 or 410 for it must not delete the second Account's
subscription. Made-up endpoints only, through the fake push service.
"""

from collections.abc import Iterator

import pytest

from apps.accounts.tests.factories import UserFactory
from apps.matches.tests.factories import MatchFactory
from apps.notifications import push, tasks
from apps.notifications.models import NotificationKind, PushSubscription
from apps.notifications.services import notify
from apps.notifications.tests.push_service import FakePushService
from apps.notifications.tests.test_push import Device
from apps.outbound_http.client import OutboundResponse, ResponseHeaders
from config.celery import app as celery_app

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def eager_retries() -> Iterator[None]:
    before = celery_app.conf.task_eager_propagates
    celery_app.conf.task_eager_propagates = False
    yield
    celery_app.conf.task_eager_propagates = before


def test_a_takeover_during_the_retry_wait_stops_the_push(
    push_service: FakePushService, monkeypatch: pytest.MonkeyPatch
) -> None:
    first, second = UserFactory.create(), UserFactory.create()
    row = Device().subscribe(first)
    posts: list[str] = []

    def taken_over_then_failed(
        url: str, headers: dict[str, str], body: bytes
    ) -> OutboundResponse:
        posts.append(url)
        PushSubscription.objects.filter(pk=row.pk).update(account=second)
        return OutboundResponse(status=503, headers=ResponseHeaders({}), body=b"")

    monkeypatch.setattr(push, "_post", taken_over_then_failed)

    tasks.send_push(
        notify(first, NotificationKind.MATCH_HELD, matches=[MatchFactory.create()])
    )

    assert len(posts) == 1
    assert PushSubscription.objects.get().account_id == second.pk


def test_a_push_for_the_old_account_is_not_sent_or_deleted(
    push_service: FakePushService,
) -> None:
    first, second = UserFactory.create(), UserFactory.create()
    row = Device().subscribe(second)
    push_service.answers = [410]

    tasks.deliver_push.delay(row.pk, first.pk, "match_held", "/notifications")

    assert push_service.sent == []
    assert PushSubscription.objects.filter(pk=row.pk, account=second).exists()


def test_a_push_for_the_owner_is_sent(push_service: FakePushService) -> None:
    owner = UserFactory.create()
    row = Device().subscribe(owner)

    tasks.deliver_push.delay(row.pk, owner.pk, "match_held", "/notifications")

    assert len(push_service.sent) == 1
