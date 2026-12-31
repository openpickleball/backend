"""What OPEN samples about emails, pushes, and webhooks (#811, ADR 0165: OD2, OD8,
OD21, OD23, OD26, OD32). Made-up data only."""

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from django.core.cache import cache
from redis.exceptions import ConnectionError as RedisConnectionError

from apps.emails import budget
from apps.operations import registry, services
from apps.operations.models import DailySample, Sample
from apps.operations.registry import ALL_STAFF, Cadence, Collector, Combine
from apps.operations.tests import webhook_records as records
from apps.webhooks.models import DeliveryError, WebhookEventStatus
from config import delivery_counts, response_times
from config.delivery_counts import EmailEnd, EmailGroup, PushEnd
from config.task_counters import WAIT_LABELS
from config.tests.counter_store import CounterStore

pytestmark = pytest.mark.django_db

HOUR = timedelta(hours=1)
DAY = timedelta(days=1)
NOW = datetime(2026, 12, 27, 12, 3, tzinfo=UTC)
# The hour and the day that ended last.
LAST_HOUR = datetime(2026, 12, 27, 11, tzinfo=UTC)
YESTERDAY = datetime(2026, 12, 26, tzinfo=UTC)

# Each metric with its number of labels, and who may see it.
HOURLY = {
    "emails_ended": 3,
    "email_send_waits": 11,
    "emails_counted_today": 1,
    "pushes_ended": 4,
    "webhook_tries": 11,
    "webhook_try_times": 11,
    "webhook_retries": 1,
    "webhook_events_lost": 2,
    "webhook_events_waiting": 1,
    "oldest_webhook_wait": 1,
    "oldest_due_webhook_event": 1,
    "webhook_endpoints_in_trouble": 2,
}
DAILY = {
    "emails_by_group": 12,
    "webhook_endpoints_turned_off": 1,
    "webhook_endpoints_on": 1,
}
GUARDED = {
    "emails_by_group": "accounts.view_user",
    "webhook_endpoints_on": "webhooks.view_webhookendpoint",
    "webhook_endpoints_turned_off": "webhooks.view_webhookendpoint",
}
FINISHED = {
    *("emails_ended", "email_send_waits", "pushes_ended", "emails_by_group"),
    *("webhook_tries", "webhook_try_times", "webhook_retries", "webhook_events_lost"),
}


def _collector(name: str) -> Collector:
    [found] = [
        one for one in registry.collectors() if name in {m.name for m in one.metrics}
    ]
    return found


def _read(name: str, at: datetime) -> dict[str, float] | None:
    """The readings of one metric that are not zero, by label. None for a gap."""
    readings = [one for one in _collector(name).read(at) if one.metric == name]
    if not readings:
        return None
    labels = [one.label for one in readings]
    assert sorted(labels) == sorted(registry.get_metric(name).labels)
    return {one.label: one.value for one in readings if one.value}


def _count_at(monkeypatch: pytest.MonkeyPatch, at: datetime) -> None:
    monkeypatch.setattr(delivery_counts, "_time", at.timestamp)


def _mark_at(monkeypatch: pytest.MonkeyPatch, at: datetime) -> None:
    _count_at(monkeypatch, at)
    delivery_counts.mark()


# Who sees what, how often


def test_od14_the_number_of_series_is_the_one_in_the_estimate() -> None:
    for name, labels in {**HOURLY, **DAILY}.items():
        assert len(registry.get_metric(name).labels) == labels, name
    assert (sum(HOURLY.values()), sum(DAILY.values())) == (49, 14)


def test_od26_only_three_metrics_are_guarded() -> None:
    for name in (*HOURLY, *DAILY):
        assert registry.get_metric(name).seen_by == GUARDED.get(name, ALL_STAFF), name


def test_od8_nothing_about_a_delivery_is_finer_than_the_hour() -> None:
    assert {registry.get_metric(name).cadence for name in HOURLY} == {Cadence.HOUR}
    assert {registry.get_metric(name).cadence for name in DAILY} == {Cadence.DAY}


def test_a_total_counts_whole_hours_or_days() -> None:
    metrics = [registry.get_metric(name) for name in (*HOURLY, *DAILY)]

    assert {one.name for one in metrics if one.finished} == FINISHED
    assert {one.name for one in metrics if one.combine is Combine.TOTAL} == FINISHED


# Emails and pushes, from the counters


def test_an_hour_of_emails_and_pushes(
    monkeypatch: pytest.MonkeyPatch, counter_store: CounterStore
) -> None:
    for minute in (0, 59):
        _count_at(monkeypatch, LAST_HOUR + timedelta(minutes=minute))
        delivery_counts.count_email(EmailEnd.SENT, EmailGroup.ACCOUNT, waited=2)
        delivery_counts.count_push(PushEnd.EXPIRED)
    delivery_counts.count_email(EmailEnd.RETRIED, EmailGroup.MATCH)
    for at in (LAST_HOUR - HOUR / 60, LAST_HOUR + HOUR):
        _count_at(monkeypatch, at)
        delivery_counts.count_email(EmailEnd.FAILED, EmailGroup.MATCH)

    assert _read("emails_ended", LAST_HOUR) == {"sent": 2, "retried": 1}
    assert _read("email_send_waits", LAST_HOUR) == {"to_5000ms": 2}
    assert _read("pushes_ended", LAST_HOUR) == {"expired": 2}


@pytest.mark.parametrize("name", ["emails_ended", "email_send_waits", "pushes_ended"])
def test_od23_an_hour_is_zero_when_it_was_marked_and_else_a_gap(
    monkeypatch: pytest.MonkeyPatch, counter_store: CounterStore, name: str
) -> None:
    assert _read(name, LAST_HOUR) is None

    _mark_at(monkeypatch, LAST_HOUR + HOUR / 2)
    assert _read(name, LAST_HOUR) == {}


def test_od2_the_labels_are_the_names_that_are_counted() -> None:
    assert registry.get_metric("emails_ended").labels == tuple(EmailEnd)
    assert registry.get_metric("pushes_ended").labels == tuple(PushEnd)
    assert registry.get_metric("email_send_waits").labels == WAIT_LABELS
    assert set(registry.get_metric("emails_by_group").labels) == {
        f"{group}.{end}" for group in EmailGroup for end in EmailEnd
    }


def test_od32_a_day_of_emails_by_group(
    monkeypatch: pytest.MonkeyPatch, counter_store: CounterStore
) -> None:
    assert _read("emails_by_group", YESTERDAY) is None

    _mark_at(monkeypatch, YESTERDAY + DAY / 2)
    assert _read("emails_by_group", YESTERDAY) == {}

    delivery_counts.count_email(EmailEnd.SENT, EmailGroup.ORGANIZER)
    delivery_counts.count_email(EmailEnd.FAILED, EmailGroup.ACCOUNT, number=4)
    assert _read("emails_by_group", YESTERDAY) == {
        "organizer.sent": 1,
        "account.failed": 4,
    }


def test_a_day_that_the_counters_no_longer_hold_is_not_asked_for(
    monkeypatch: pytest.MonkeyPatch, counter_store: CounterStore
) -> None:
    """Every kept day without a row is asked for every 5 minutes."""
    _count_at(monkeypatch, NOW)
    asked = []
    for ago in range(1, 397):
        before = counter_store.calls
        assert _read("emails_by_group", registry.floor(NOW, DAY) - ago * DAY) is None
        if counter_store.calls > before:
            asked.append(ago)

    # The key of a day goes three days after the day ended.
    assert asked == [1, 2, 3]


def test_the_emails_that_count_toward_the_budget_of_today() -> None:
    assert _read("emails_counted_today", NOW) == {}

    budget.count_send()
    budget.count_send()

    assert _read("emails_counted_today", NOW) == {"": 2}


def test_od21_a_budget_that_cannot_be_read_is_a_gap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def get(*args: Any, **kwargs: Any) -> None:
        raise RedisConnectionError

    monkeypatch.setattr(cache, "get", get)

    with pytest.raises(RedisConnectionError):
        budget.count_today()
    with pytest.raises(RedisConnectionError):
        _read("emails_counted_today", NOW)
    # The other reader keeps its promise.
    assert budget.used_today() is None


# Webhooks, from the database


def test_an_hour_of_webhook_tries() -> None:
    of = records.event()
    records.tried(of, LAST_HOUR, status_code=503, duration_ms=80)
    records.tried(of, LAST_HOUR + HOUR / 2, error=DeliveryError.TLS, duration_ms=9)
    records.tried(of, LAST_HOUR + HOUR, status_code=200, duration_ms=10)
    records.ended(WebhookEventStatus.EXPIRED, LAST_HOUR)
    records.ended(WebhookEventStatus.EXPIRED, LAST_HOUR + HOUR)

    assert _read("webhook_tries", LAST_HOUR) == {"server_error": 1, "tls": 1}
    assert _read("webhook_try_times", LAST_HOUR) == {"to_100ms": 1}
    assert _read("webhook_retries", LAST_HOUR) == {"": 1}
    assert _read("webhook_events_lost", LAST_HOUR) == {"expired": 1}
    assert registry.get_metric("webhook_try_times").labels == response_times.LABELS


def test_what_waits_and_who_is_in_trouble_now() -> None:
    assert _read("webhook_events_waiting", NOW) == {}
    assert _read("oldest_webhook_wait", NOW) == {}
    assert _read("oldest_due_webhook_event", NOW) == {}

    records.event(next_attempt_at=NOW - HOUR)
    records.event(next_attempt_at=NOW + HOUR)
    records.endpoint(resting_until=NOW + HOUR)
    records.endpoint(failing_since=NOW - HOUR)
    records.endpoint(disabled_at=NOW, disabled_by_open=True)

    assert _read("webhook_events_waiting", NOW) == {"": 2}
    assert _read("oldest_webhook_wait", NOW) == {"": 3600}
    assert _read("oldest_due_webhook_event", NOW) == {"": 3600}
    assert _read("webhook_endpoints_in_trouble", NOW) == {"resting": 1, "failing": 1}
    assert _read("webhook_endpoints_turned_off", NOW) == {"": 1}
    assert _read("webhook_endpoints_on", NOW) == {"": 4}


# Through the task


def test_the_task_stores_them_all(
    monkeypatch: pytest.MonkeyPatch, counter_store: CounterStore
) -> None:
    _mark_at(monkeypatch, LAST_HOUR)
    _mark_at(monkeypatch, YESTERDAY)

    services.take_samples(NOW)

    stored = set(Sample.objects.values_list("metric", flat=True))
    stored |= set(DailySample.objects.values_list("metric", flat=True))
    assert not {*HOURLY, *DAILY} - stored
    days = DailySample.objects.filter(metric="emails_by_group")
    assert set(days.values_list("day", flat=True)) == {YESTERDAY.date()}
