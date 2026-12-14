"""The days on which a failing endpoint lost events (#87, ADR 0137): how
many there must be, what a day is, and after how long endpoints that never
work are turned off. Made-up data only."""

from datetime import UTC, datetime, timedelta

import pytest
from django.conf import settings
from django.utils import timezone

from apps.webhooks import delivery, tasks
from apps.webhooks.models import WebhookEndpoint, WebhookEvent
from apps.webhooks.tests.builders import failing_event, lost_events, match_event
from apps.webhooks.tests.factories import WebhookEventFactory
from apps.webhooks.tests.receiver import FakeReceiver

pytestmark = pytest.mark.django_db

NOON = datetime(2026, 3, 5, 12, tzinfo=UTC)


class Clock:
    """The time OPEN reads, which a test moves."""

    def __init__(self, now: datetime) -> None:
        self.now = now


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    clock = Clock(NOON)
    monkeypatch.setattr(timezone, "now", lambda: clock.now)
    return clock


def _due(event: WebhookEvent, at: datetime) -> WebhookEvent:
    """``event`` as written ``at``: the model's defaults read the real
    clock."""
    WebhookEvent.objects.filter(pk=event.pk).update(created_at=at, next_attempt_at=at)
    return event


# How many days, and what a day is


@pytest.mark.parametrize(("days", "off"), [(1, False), (2, False), (3, True)])
def test_the_lost_events_must_fall_on_three_days(
    days: int, off: bool, clock: Clock, webhook_receiver: FakeReceiver
) -> None:
    """However many they are. The event this try ends is today's."""
    webhook_receiver.answers = [404]
    event = _due(failing_event(hours=100, lost=0), NOON)
    for day in range(days):
        ended = timedelta(days=day, hours=1)
        for _ in range(10):
            lost_events(event.endpoint, 1, ended_ago=ended)

    tasks.deliver_event(event.pk)

    assert WebhookEndpoint.objects.get().is_off_by_open is off


@pytest.mark.parametrize("zone", ["UTC", "America/Los_Angeles", "Pacific/Auckland"])
@pytest.mark.parametrize(
    ("first", "second", "off"),
    [
        # One microsecond apart, on two days.
        (
            datetime(2026, 3, 3, 23, 59, 59, 999999, tzinfo=UTC),
            datetime(2026, 3, 4, tzinfo=UTC),
            True,
        ),
        # Almost 24 hours apart, on one day.
        (
            datetime(2026, 3, 4, tzinfo=UTC),
            datetime(2026, 3, 4, 23, 59, 59, 999999, tzinfo=UTC),
            False,
        ),
    ],
    ids=["two-days", "one-day"],
)
def test_a_day_is_a_day_in_utc(
    first: datetime,
    second: datetime,
    off: bool,
    zone: str,
    clock: Clock,
    webhook_receiver: FakeReceiver,
) -> None:
    """Never in the current time zone, which something else may have set."""
    webhook_receiver.answers = [404]
    event = _due(failing_event(hours=73, lost=0), NOON)
    for ended in (first, first, second, second):
        lost_events(event.endpoint, 1, ended_ago=NOON - ended)

    with timezone.override(zone):
        tasks.deliver_event(event.pk)

    assert WebhookEndpoint.objects.get().is_off_by_open is off


# After how long an endpoint that never works is turned off


@pytest.mark.parametrize(
    ("answer", "every", "start_hour", "jitter", "least", "most"),
    [
        # A refusal ends its event at once, so every day with an event is a
        # day with a lost one.
        (401, timedelta(hours=1), 12, 0, 3, 3.1),
        (401, timedelta(days=1), 12, 0, 4, 4.1),
        (401, timedelta(days=7), 12, 0, 28, 28.1),
        # A 5xx is tried again, so an event ends about a day later.
        (503, timedelta(hours=4), 12, 0.25, 3, 3.1),
        (503, timedelta(days=1), 12, 0, 4.5, 5.5),
        (503, timedelta(days=1), 12, 0.25, 4.5, 5.5),
        (503, timedelta(days=7), 12, 0.25, 28.5, 29.5),
        # A busy endpoint rests for half an hour after each failure. Only
        # the first events get all their tries, after two days. The later
        # ones expire when they are 72 hours old.
        (503, timedelta(hours=1), 23, 0, 4, 4.2),
        (503, timedelta(hours=1), 23, 0.25, 3, 4),
        # A busier one loses no event before that, so the third date can
        # come two days later. This is the longest.
        (503, timedelta(minutes=20), 0, 0, 4.9, 5.1),
    ],
    ids=[
        "401-hourly",
        "401-daily",
        "401-weekly",
        "503-every-4-hours",
        "503-daily",
        "503-daily-late-tries",
        "503-weekly",
        "503-hourly",
        "503-hourly-late-tries",
        "503-every-20-minutes",
    ],
)
def test_an_endpoint_that_never_works_is_turned_off(
    answer: int,
    every: timedelta,
    start_hour: int,
    jitter: float,
    least: float,
    most: float,
    clock: Clock,
    webhook_receiver: FakeReceiver,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """In days since the first failure. Events come at an even rate, and
    the tasks run as they do in production: one for each new event, the
    minute's run, and the retention sweep."""
    webhook_receiver.otherwise = answer
    monkeypatch.setattr(delivery, "_jitter", lambda: jitter)
    monkeypatch.setattr(
        tasks.deliver_event,
        "apply_async",
        lambda args, *, expires: tasks.deliver_event(*args),
    )
    # A failure lets the endpoint rest, so a run sends only one anyway.
    monkeypatch.setattr(settings, "WEBHOOK_DISPATCH_PER_ENDPOINT", 1)
    start = clock.now = datetime(2026, 3, 2, start_hour, tzinfo=UTC)
    first = _due(match_event(), start)
    tasks.deliver_event(first.pk)
    next_event = start + every

    endpoint = WebhookEndpoint.objects.get()
    while endpoint.is_active and clock.now < start + timedelta(days=35):
        waiting = delivery._ready(datetime.max.replace(tzinfo=UTC)).order_by(
            "next_attempt_at"
        )
        due = waiting.values_list("next_attempt_at", flat=True).first()
        wakes = [next_event]
        if due is not None:
            wakes.append(max(due, endpoint.resting_until or due))
        clock.now = max(min(wakes), clock.now + timedelta(minutes=1))
        while next_event <= clock.now:
            event = WebhookEventFactory.create(
                endpoint=endpoint,
                match=first.match,
                created_at=next_event,
                next_attempt_at=next_event,
            )
            tasks.deliver_event(event.pk)
            tasks.sweep_events()
            next_event += every
        tasks.send_due_events()
        endpoint.refresh_from_db()

    assert endpoint.disabled_at is not None
    assert endpoint.is_off_by_open
    assert least <= (endpoint.disabled_at - start) / timedelta(days=1) <= most
