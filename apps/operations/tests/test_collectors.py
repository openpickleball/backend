"""What the first collectors read (#804). Made-up data only."""

from datetime import timedelta
from typing import Any

import pytest
from django.conf import settings
from django.core.cache import cache
from django.utils import timezone

from apps.emails.models import QueuedEmail
from apps.operations import registry
from apps.operations.registry import Reading
from config import operations
from config.celery import HEARTBEAT_CACHE_KEY

NOW = timezone.now()


def _read(name: str) -> list[Reading]:
    [collector] = [
        c for c in registry.collectors() if name in {m.name for m in c.metrics}
    ]
    return list(collector.read(NOW))


def _email(age: timedelta) -> None:
    email = QueuedEmail.objects.create(
        subject="Made up", body="Made up", to="made-up@example.com"
    )
    QueuedEmail.objects.filter(pk=email.pk).update(created_at=NOW - age)


def test_queue_lengths_have_one_reading_for_each_queue(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sizes = {queue.name: n for n, queue in enumerate(settings.CELERY_TASK_QUEUES)}
    monkeypatch.setattr(operations, "broker_queue_sizes", lambda: sizes)

    assert _read("queue_length") == [
        Reading("queue_length", n, name) for name, n in sizes.items()
    ]


@pytest.mark.django_db
def test_waiting_emails_are_counted_with_the_oldest_age() -> None:
    _email(timedelta(seconds=30))
    _email(timedelta(seconds=90))

    assert _read("emails_waiting") == [
        Reading("emails_waiting", 2),
        Reading("oldest_email_age", 90),
    ]


@pytest.mark.django_db
def test_an_empty_outbox_is_zero_and_not_a_gap() -> None:
    assert _read("emails_waiting") == [
        Reading("emails_waiting", 0),
        Reading("oldest_email_age", 0),
    ]


@pytest.mark.django_db
def test_an_email_queued_during_the_run_has_no_negative_age() -> None:
    _email(timedelta(seconds=-5))
    assert Reading("oldest_email_age", 0) in _read("oldest_email_age")


@pytest.mark.parametrize(("age", "expected"), [(120, 120), (-5, 0)])
def test_the_heartbeat_age(age: int, expected: int) -> None:
    cache.set(HEARTBEAT_CACHE_KEY, NOW - timedelta(seconds=age))
    assert _read("worker_heartbeat_age") == [Reading("worker_heartbeat_age", expected)]


def test_od21_no_stored_heartbeat_is_a_gap() -> None:
    cache.delete(HEARTBEAT_CACHE_KEY)
    assert _read("worker_heartbeat_age") == []


def test_no_transaction_is_open_while_another_service_answers() -> None:
    database: dict[str, Any] = {
        metric.name: collector.database
        for collector in registry.collectors()
        for metric in collector.metrics
    }
    assert database["queue_length"] is False
    assert database["worker_heartbeat_age"] is False
    assert database["emails_waiting"] is True
