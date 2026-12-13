"""Queuing a webhook event, checking it again, and the sweep (#85).

``test_delivery.py`` covers sending (#86). Made-up data only.
"""

import logging
from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pytest
from celery.schedules import crontab
from django.conf import settings
from django.db import transaction
from django.utils import timezone
from kombu.exceptions import OperationalError
from pytest_django import DjangoCaptureOnCommitCallbacks

from apps.matches.models import Match, MatchFormat
from apps.matches.services import record_match
from apps.matches.tests.conftest import WORKFLOW_GAMES, WORKFLOW_PLAYED_ON
from apps.matches.tests.factories import direct_application
from apps.partners.approval import suspend_application
from apps.partners.tests.factories import approved_application, reviewer
from apps.platform_links import services as links
from apps.players.tests.factories import PlayerFactory
from apps.webhooks import outbox, tasks
from apps.webhooks.models import (
    WebhookDelivery,
    WebhookEndpoint,
    WebhookEvent,
    WebhookEventStatus,
    WebhookEventType,
)
from apps.webhooks.tests.builders import endpoint_for, link_player
from apps.webhooks.tests.factories import (
    URL_MARKER,
    WebhookDeliveryFactory,
    WebhookEventFactory,
)
from config.celery import app as celery_app

pytestmark = pytest.mark.django_db


@pytest.fixture
def queued(monkeypatch: pytest.MonkeyPatch) -> list[tuple[Any, ...]]:
    """The arguments ``deliver_event`` was queued with; it does not run."""
    calls: list[tuple[Any, ...]] = []
    monkeypatch.setattr(tasks.deliver_event, "delay", lambda *args: calls.append(args))
    return calls


def _submit() -> Match:
    """A confirmed direct match of a new application with two endpoints."""
    application = direct_application(trial=False)
    endpoint_for(application)
    endpoint_for(application)
    return record_match(
        format=MatchFormat.SINGLES,
        team_a=[PlayerFactory.create()],
        team_b=[PlayerFactory.create()],
        games=WORKFLOW_GAMES,
        played_on=WORKFLOW_PLAYED_ON,
        match_type="tournament",
        submitted_by_application=application,
        external_id="made-up-1",
    ).match


def _rating_event() -> WebhookEvent:
    """A waiting rating event of a linked player."""
    application = approved_application()
    player = PlayerFactory.create()
    link_player(application, player)
    event: WebhookEvent = WebhookEventFactory.create(
        endpoint=endpoint_for(application),
        event_type=WebhookEventType.RATING_UPDATED,
        player=player,
        match=None,
    )
    return event


# Queuing


def test_each_event_queues_one_task_with_its_row_id_after_commit(
    queued: list[tuple[Any, ...]],
    django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks,
) -> None:
    with django_capture_on_commit_callbacks(execute=True):
        _submit()
        assert queued == []

    assert sorted(queued) == [
        (pk,) for pk in WebhookEvent.objects.order_by("pk").values_list("pk", flat=True)
    ]
    assert len(queued) == 2


def test_a_rolled_back_change_queues_nothing(
    queued: list[tuple[Any, ...]],
    django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks,
) -> None:
    with django_capture_on_commit_callbacks(execute=True), transaction.atomic():
        _submit()
        transaction.set_rollback(True)

    assert queued == []
    assert WebhookEvent.objects.count() == 0


def test_a_broker_outage_keeps_the_change_and_the_event(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks,
) -> None:
    def down(*args: object) -> None:
        raise OperationalError("redis://made-up-broker-marker")

    monkeypatch.setattr(tasks.deliver_event, "delay", down)

    with (
        caplog.at_level(logging.DEBUG),
        django_capture_on_commit_callbacks(execute=True),
    ):
        match = _submit()

    assert Match.objects.filter(pk=match.pk).exists()
    events = list(WebhookEvent.objects.order_by("pk"))
    assert [
        record.getMessage()
        for record in caplog.records
        if record.name == outbox.__name__
    ] == [
        f"Could not queue webhook event {event.pk} (OperationalError)."
        for event in events
    ]
    assert "made-up-broker-marker" not in caplog.text
    assert URL_MARKER not in caplog.text


def test_the_tasks_run_on_the_webhooks_queue() -> None:
    for task in (tasks.deliver_event, tasks.sweep_events):
        assert celery_app.amqp.router.route({}, task.name)["queue"].name == "webhooks"
        assert task.time_limit is not None
        assert task.soft_time_limit is not None
        assert task.soft_time_limit < task.time_limit < 3600


# The second check


def test_an_event_still_allowed_stays(
    django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks,
) -> None:
    rating = _rating_event()

    tasks.deliver_event(rating.pk)
    tasks.deliver_event(rating.pk)

    kept = WebhookEvent.objects.get()
    assert kept == rating
    assert kept.status == WebhookEventStatus.DELIVERED
    with django_capture_on_commit_callbacks(execute=True):
        _submit()
    assert WebhookEvent.objects.count() == 3


def _remove_link(event: WebhookEvent) -> None:
    assert event.player is not None
    links.remove_player_link(event.endpoint.application, event.player.account)


def _deactivate(event: WebhookEvent) -> None:
    assert event.player is not None
    event.player.account.is_active = False
    event.player.account.save(update_fields=["is_active"])


def _suspend(event: WebhookEvent) -> None:
    suspend_application(
        event.endpoint.application, actor=reviewer(), reason="Made-up reason."
    )


def _turn_off(event: WebhookEvent) -> None:
    WebhookEndpoint.objects.filter(pk=event.endpoint_id).update(
        disabled_at=timezone.now()
    )


@pytest.mark.parametrize("end", [_remove_link, _deactivate, _suspend, _turn_off])
def test_an_event_no_longer_allowed_is_deleted(
    end: Callable[[WebhookEvent], None],
) -> None:
    event = _rating_event()
    kept = _rating_event()

    end(event)
    tasks.deliver_event(event.pk)

    assert list(WebhookEvent.objects.all()) == [kept]


def test_the_recheck_says_whether_an_event_may_go() -> None:
    event = _rating_event()

    assert outbox.recheck_event(event.pk) is True
    _remove_link(event)
    assert outbox.recheck_event(event.pk) is False
    assert outbox.recheck_event(event.pk) is False


def test_an_event_already_gone_is_nothing_to_do() -> None:
    tasks.deliver_event(0)


# The sweep


def test_the_sweep_deletes_only_events_past_the_retention_period() -> None:
    now = timezone.now()
    limit = timedelta(days=settings.WEBHOOK_EVENT_RETENTION_DAYS)
    old = [
        WebhookEventFactory.create(created_at=now - limit - timedelta(minutes=1))
        for _ in range(3)
    ]
    young = WebhookEventFactory.create(created_at=now - limit + timedelta(hours=1))

    tasks.sweep_events()
    tasks.sweep_events()

    assert list(WebhookEvent.objects.all()) == [young]
    assert len(old) == 3


def test_the_sweep_deletes_more_than_one_batch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(outbox, "SWEEP_BATCH", 2)
    for _ in range(5):
        WebhookEventFactory.create(created_at=timezone.now() - timedelta(days=400))

    assert outbox.sweep_events() == 5
    assert WebhookEvent.objects.count() == 0


def test_the_sweep_deletes_an_events_tries_with_it() -> None:
    old = WebhookEventFactory.create(created_at=timezone.now() - timedelta(days=31))
    for number in (1, 2):
        WebhookDeliveryFactory.create(webhook_event=old, attempt=number)
    kept = WebhookDeliveryFactory.create()

    tasks.sweep_events()

    assert list(WebhookDelivery.objects.all()) == [kept]


def test_the_sweep_deletes_the_old_tries_of_events_that_were_dropped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(outbox, "SWEEP_BATCH", 2)
    now = timezone.now()
    limit = timedelta(days=settings.WEBHOOK_EVENT_RETENTION_DAYS)
    for _ in range(5):
        WebhookDeliveryFactory.create(started_at=now - limit - timedelta(minutes=1))
    young = WebhookDeliveryFactory.create(started_at=now - limit + timedelta(hours=1))
    # A try whose event is still there goes only with it.
    event = WebhookEventFactory.create()
    held = WebhookDeliveryFactory.create(
        webhook_event=event, started_at=now - timedelta(days=400)
    )
    WebhookEvent.objects.exclude(pk=event.pk).delete()

    tasks.sweep_events()

    assert set(WebhookDelivery.objects.all()) == {young, held}


def test_the_sweep_runs_daily() -> None:
    entry = settings.CELERY_BEAT_SCHEDULE["sweep-webhook-events"]

    assert settings.WEBHOOK_EVENT_RETENTION_DAYS == 30
    assert entry["task"] == tasks.sweep_events.name
    assert entry["schedule"] == crontab(hour=4, minute=55)
    assert entry["options"] == {"expire_seconds": 3600}
