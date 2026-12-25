"""When push subscriptions and notifications go (issue #369, ADR 0075).

Signing out of a device, or ending its session from the session list,
deletes that device's push subscription; a session that only times out
keeps it, unlinked. The daily sweep deletes subscriptions not registered
again in 60 days and notifications 90 days old or beyond the newest 500
of an Account. Made-up data and endpoints only.
"""

import json
from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import pytest
from allauth.account.models import EmailAddress
from allauth.usersessions.models import UserSession
from celery.schedules import crontab
from django.conf import settings
from django.core.cache import cache
from django.test import override_settings
from django.utils import timezone

from apps.accounts.sessions import forget_session, sweep_user_sessions
from apps.accounts.tests.factories import DEFAULT_PASSWORD, UserFactory
from apps.accounts.tests.headless import APP, BROWSER, HeadlessSession, csrf_header
from apps.matches.tests.factories import MatchFactory
from apps.notifications import tasks
from apps.notifications.models import Notification, NotificationKind, PushSubscription
from apps.notifications.services import notify, sweep_notifications
from apps.notifications.tests.test_api import _receiver_keys
from config.celery import app as celery_app

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.usefixtures("commit_after_each_request"),
]

ENDPOINT = "https://fcm.googleapis.com/fcm/send/made-up-device"


@pytest.fixture(autouse=True)
def _clean_cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


def _signed_in(base: str, account: Any) -> HeadlessSession:
    session = HeadlessSession(base)
    assert session.login(account.email, DEFAULT_PASSWORD).status_code == 200
    return session


def _account() -> Any:
    account = UserFactory.create()
    EmailAddress.objects.create(
        user=account, email=account.email, verified=True, primary=True
    )
    return account


def _register(session: HeadlessSession, endpoint: str) -> None:
    headers = (
        csrf_header(session.client)
        if session.base == BROWSER
        else {"X-Session-Token": session.token or ""}
    )
    response = session.client.post(
        "/api/v1/me/push-subscriptions",
        json.dumps({"endpoint": endpoint, "keys": _receiver_keys()}),
        content_type="application/json",
        headers=headers,
    )
    assert response.status_code == 204


def _key(session: HeadlessSession) -> str:
    key = session.store().session_key
    assert key
    return key


@pytest.mark.parametrize("base", [APP, BROWSER])
def test_signing_out_deletes_that_devices_subscription_only(base: str) -> None:
    account = _account()
    leaving, staying = _signed_in(base, account), _signed_in(APP, account)
    _register(leaving, f"{ENDPOINT}-leaving")
    _register(staying, f"{ENDPOINT}-staying")

    assert leaving.logout().status_code == 401

    assert [row.endpoint for row in PushSubscription.objects.all()] == [
        f"{ENDPOINT}-staying"
    ]


@pytest.mark.parametrize("base", [APP, BROWSER])
def test_ending_a_session_from_the_list_deletes_its_subscription(base: str) -> None:
    account = _account()
    current, other = _signed_in(base, account), _signed_in(APP, account)
    _register(current, f"{ENDPOINT}-current")
    _register(other, f"{ENDPOINT}-other")
    listed = current.get("auth/sessions").json()["data"]
    other_id = next(item["id"] for item in listed if not item["is_current"])

    response = current.delete_json("auth/sessions", {"sessions": [other_id]})

    assert response.status_code == 200
    assert [row.endpoint for row in PushSubscription.objects.all()] == [
        f"{ENDPOINT}-current"
    ]


def test_a_session_that_times_out_keeps_its_subscription() -> None:
    account = _account()
    session = _signed_in(APP, account)
    _register(session, ENDPOINT)

    forget_session(_key(session))
    sweep_user_sessions()

    # The link is soft: it names a row that is gone, which is unlinked in
    # effect, and nothing deleted the subscription.
    row = PushSubscription.objects.get()
    assert row.session_id is not None
    assert not UserSession.objects.exists()


def _subscription(account: Any, endpoint: str, days_ago: int) -> PushSubscription:
    from apps.notifications.models import endpoint_hash

    row: PushSubscription = PushSubscription.objects.create(
        account=account,
        endpoint=endpoint,
        endpoint_hash=endpoint_hash(endpoint),
        p256dh="made-up",
        auth="made-up",
        last_used_at=timezone.now() - timedelta(days=days_ago),
    )
    return row


def test_the_sweep_deletes_subscriptions_unused_for_60_days() -> None:
    account = UserFactory.create()
    _subscription(account, f"{ENDPOINT}-old", 61)
    kept = _subscription(account, f"{ENDPOINT}-new", 59)

    sweep_notifications()

    assert list(PushSubscription.objects.all()) == [kept]


def test_the_sweep_deletes_notifications_older_than_90_days() -> None:
    account = UserFactory.create()
    old, new = notify(
        account,
        NotificationKind.MATCH_HELD,
        matches=[MatchFactory.create(), MatchFactory.create()],
    )
    Notification.objects.filter(pk=old).update(
        created_at=timezone.now() - timedelta(days=91)
    )
    Notification.objects.filter(pk=new).update(
        created_at=timezone.now() - timedelta(days=89)
    )

    sweep_notifications()

    assert list(Notification.objects.values_list("pk", flat=True)) == [new]


@override_settings(NOTIFICATIONS_PER_ACCOUNT=2)
def test_the_sweep_keeps_the_newest_per_account() -> None:
    account, other = UserFactory.create(), UserFactory.create()
    ids = [
        Notification.objects.create(
            account=account,
            kind=NotificationKind.MATCH_HELD,
            match=MatchFactory.create(),
            created_at=timezone.now() - timedelta(minutes=10 - index),
        ).pk
        for index in range(4)
    ]
    theirs = Notification.objects.create(
        account=other, kind=NotificationKind.MATCH_HELD, match=MatchFactory.create()
    )

    sweep_notifications()

    assert set(Notification.objects.values_list("pk", flat=True)) == {
        *ids[2:],
        theirs.pk,
    }


def test_the_sweep_task_runs_daily_on_default() -> None:
    task = tasks.sweep_notifications
    assert task.name == "apps.notifications.tasks.sweep_notifications"
    assert celery_app.amqp.router.route({}, task.name)["queue"].name == "default"
    assert task.time_limit is not None
    assert task.time_limit < 3600
    entry = settings.CELERY_BEAT_SCHEDULE["sweep-notifications"]
    assert entry["task"] == task.name
    assert entry["schedule"] == crontab(hour=4, minute=30)
    assert entry["options"] == {"expire_seconds": 3600}
    assert task() is None
