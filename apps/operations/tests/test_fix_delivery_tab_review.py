"""What the first review of the Delivery tab found (#811, ADR 0165: OD21, OD23,
OD26). Made-up data only."""

import re
from datetime import UTC, date, datetime, timedelta

import pytest
from django.contrib.auth.models import Permission
from django.test import Client

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.emails.tasks import sweep_queued_emails
from apps.operations import registry
from apps.operations.models import DailySample, Sample
from apps.operations.services import TimeRange, take_samples
from apps.operations.tests import webhook_records as records
from apps.operations.tests.dashboard_privacy import FRAGMENT, REFRESH, page_url
from config import counters, delivery_counts
from config.tests.counter_store import CounterStore

pytestmark = pytest.mark.django_db

NOW = datetime(2026, 12, 27, 12, 4, tzinfo=UTC)
SLOT = datetime(2026, 12, 27, 12, tzinfo=UTC)
HOUR = timedelta(hours=1)
LAST_HOUR = SLOT - HOUR
ENDPOINTS = "view_webhookendpoint"


@pytest.fixture(autouse=True)
def _clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("django.utils.timezone.now", lambda: NOW)


def _staff(*codenames: str) -> User:
    account: User = UserFactory.create(is_staff=True)
    account.user_permissions.set(Permission.objects.filter(codename__in=codenames))
    return account


def _html(
    client: Client, user: User, time_range: TimeRange = TimeRange.DAY, slug: str = ""
) -> str:
    client.force_login(user)
    return client.get(page_url(slug, time_range)).content.decode()


def _text(client: Client, user: User, time_range: TimeRange = TimeRange.DAY) -> str:
    """The words of the Delivery tab."""
    html = _html(client, user, time_range, "delivery")
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html)).replace("&nbsp;", " ")


def _store_hour(metric: str, value: float) -> None:
    for label in registry.get_metric(metric).labels:
        Sample.objects.create(metric=metric, label=label, at=LAST_HOUR, value=value)


# A part that is not stored


def test_od21_lost_events_that_are_not_stored_are_not_zero(client: Client) -> None:
    """The tries and the lost events are read by two collectors, so one of them can
    fail alone."""
    _store_hour("webhook_tries", 7)
    _store_hour("webhook_retries", 5)

    text = _text(client, _staff())

    assert "Delivered 7" in text
    assert "not the first of their event: 5" in text
    assert "Not sent within 72 hours" not in text
    assert "lost events in this time range is stored yet" in text


def test_od21_lost_events_show_when_the_tries_are_not_stored(client: Client) -> None:
    _store_hour("webhook_events_lost", 4)

    text = _text(client, _staff())

    assert "Not sent within 72 hours 4" in text
    assert "not the first of their event" not in text
    assert "tries in this time range is stored yet" in text


# The endpoints that OPEN turned off


@pytest.mark.parametrize("time_range", TimeRange)
def test_od26_turned_off_endpoints_need_the_permission_of_their_total(
    client: Client, time_range: TimeRange
) -> None:
    for ago in range(3):
        DailySample.objects.create(
            metric="webhook_endpoints_turned_off",
            day=date(2026, 12, 27) - timedelta(days=ago),
            samples=1,
            **dict.fromkeys(("minimum", "average", "maximum", "last"), 4711),
        )
    metric = registry.get_metric("webhook_endpoints_turned_off")
    assert metric.seen_by == f"webhooks.{ENDPOINTS}"

    # The page shows the address. The factory's holds a number that can match
    # the one looked for by chance (#953).
    client.force_login(UserFactory.create(is_staff=True, email="staff@example.org"))
    for slug in ("", "delivery"):
        for headers in ({}, FRAGMENT, REFRESH):
            page = client.get(page_url(slug, time_range), headers=headers)
            html = page.content.decode()
            assert "turned off by OPEN" not in html
            assert "endpoints-turned-off" not in html
            assert "4711" not in html.replace(",", "")

    html = _html(client, _staff(ENDPOINTS), time_range, "delivery")
    assert "4,711 on 2026-12-27" in html
    assert 'id="webhook-endpoints-turned-off' in html


# A backlog at an endpoint that is busy


def test_a_backlog_at_a_busy_endpoint_tells_its_real_age(client: Client) -> None:
    """A try at the endpoint starts the wait of the public status again, but not
    the time since the events were due."""
    first = records.event(next_attempt_at=SLOT - 5 * HOUR)
    records.event(first.endpoint, next_attempt_at=SLOT - HOUR)
    records.event(next_attempt_at=SLOT + 9 * HOUR)
    records.sandbox_event(next_attempt_at=SLOT - 9 * HOUR)
    records.tried(first, SLOT - timedelta(seconds=40), status_code=200)

    take_samples(SLOT)

    stored = dict(
        Sample.objects.filter(metric__contains="webhook").values_list("metric", "value")
    )
    assert stored["oldest_webhook_wait"] == 40
    assert stored["oldest_due_webhook_event"] == 5 * 60 * 60
    assert "Webhook events waiting 3, the oldest due for 5 hours" in _text(
        client, _staff()
    ).replace("\xa0", " ")


# The hours before the deploy


def test_od23_an_hour_before_anything_was_counted_is_a_gap(
    monkeypatch: pytest.MonkeyPatch, counter_store: CounterStore
) -> None:
    """The worker marked its own key before it knew how to count an email."""
    before = LAST_HOUR - HOUR
    for hour in (before, LAST_HOUR):
        key = counters.window_key("worker", hour.timestamp())
        counter_store.hashes[key] = {"ticks": "1"}
    # The deploy, and the first sweep after it.
    deployed = LAST_HOUR + HOUR / 2
    monkeypatch.setattr(delivery_counts, "_time", deployed.timestamp)
    sweep_queued_emails()

    take_samples(NOW)

    for metric in ("emails_ended", "email_send_waits", "pushes_ended"):
        stored = Sample.objects.filter(metric=metric)
        assert set(stored.values_list("at", "value")) == {(LAST_HOUR, 0)}, metric
