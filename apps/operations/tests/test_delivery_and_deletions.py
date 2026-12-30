"""What an Account deletion shows in the numbers of the Delivery tab (#811, ADR
0165, OD8). Made-up data only."""

from datetime import datetime, timedelta
from typing import Any

import pytest
from django.utils import timezone

from apps.accounts.deletion import delete_account
from apps.clubs.tests.factories import OrganizerMemberFactory
from apps.emails.models import QueuedEmail
from apps.matches.models import MatchFormat, MatchStatus, Team
from apps.operations import delivery_health, registry
from apps.operations.models import DailySample, Sample
from apps.operations.registry import floor
from apps.operations.services import take_samples
from apps.operations.tests import webhook_records as records
from apps.players.tests.factories import PlayerFactory
from apps.ratings.tests.builders import saved_match
from apps.webhooks.models import (
    WebhookEvent,
    WebhookEventStatus,
    WebhookEventType,
)
from config import delivery_counts
from config.delivery_counts import EmailEnd, EmailGroup, PushEnd

pytestmark = pytest.mark.django_db

DAY = timedelta(days=1)
HOUR = timedelta(hours=1)
# What is counted from the rating events of a player and their tries.
OF_THE_EVENTS = {
    *("webhook_tries", "webhook_try_times", "webhook_retries"),
    "webhook_events_lost",
}


def _numbers(now: datetime) -> dict[str, dict[str, float]]:
    """Each number of the tab by label. What counts a day or an hour that ended is
    read for the last one."""
    shown = {chart.metric for chart in delivery_health.CHARTS} | {
        "webhook_retries",
        "webhook_endpoints_on",
    }
    found: dict[str, dict[str, float]] = {}
    for one in registry.collectors():
        if not {metric.name for metric in one.metrics} & shown:
            continue
        step = one.metrics[0].cadence.value
        at = floor(now, step) - step if one.finished else now
        for reading in one.read(at):
            found.setdefault(reading.metric, {})[reading.label] = reading.value
    return found


def _stored() -> set[tuple[str, str, object, float]]:
    return {
        *Sample.objects.values_list("metric", "label", "at", "value"),
        *DailySample.objects.values_list("metric", "label", "day", "last"),
    }


def _count_each_end(at: datetime, monkeypatch: pytest.MonkeyPatch) -> None:
    with monkeypatch.context() as patch:
        patch.setattr(delivery_counts, "_time", at.timestamp)
        for end in EmailEnd:
            delivery_counts.count_email(end, EmailGroup.ACCOUNT, waited=1.0)
        for push_end in PushEnd:
            delivery_counts.count_push(push_end)


def test_od8_an_account_deletion_moves_no_stored_number(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The rating events that wait for a deleted player go, so the events that wait
    are hourly. An hour that ended is stored once, so it never moves."""
    now = timezone.now()
    before_now = floor(now, HOUR) - HOUR / 2
    player = PlayerFactory.create()
    account = player.account
    OrganizerMemberFactory.create(account=account)
    match, _ = saved_match(
        match_format=MatchFormat.SINGLES,
        players={Team.A: [player], Team.B: [PlayerFactory.create()]},
        confirm=[(Team.A, 0), (Team.B, 0)],
        status=MatchStatus.CONFIRMED,
    )
    rating: dict[str, Any] = {
        "event_type": WebhookEventType.RATING_UPDATED,
        "player": player,
        "payload": {"player": str(player.public_code)},
    }
    of_the_match: dict[str, Any] = {
        "event_type": WebhookEventType.MATCH_CONFIRMED,
        "match": match,
        "payload": {"match": str(match.public_code)},
    }
    for values in (rating, of_the_match):
        waits = records.event(**values)
        WebhookEvent.objects.filter(pk=waits.pk).update(next_attempt_at=now - 2 * HOUR)
        for status in (
            *(WebhookEventStatus.FAILED, WebhookEventStatus.EXPIRED),
            WebhookEventStatus.DELIVERED,
        ):
            ended = records.ended(status, before_now)
            WebhookEvent.objects.filter(pk=ended.pk).update(**values)
            records.tried(
                ended, before_now, status_code=503, duration_ms=300, attempt=2
            )
    records.endpoint(failing_since=now - HOUR)
    records.endpoint(failing_since=now - HOUR, resting_until=now + HOUR)
    records.endpoint(disabled_at=before_now, disabled_by_open=True)
    _count_each_end(before_now, monkeypatch)
    _count_each_end(now - DAY, monkeypatch)
    email = QueuedEmail.objects.create(
        template="account/email/email_confirmation",
        to=account.email,
        subject="A made-up email",
        body="Hello",
    )
    QueuedEmail.objects.filter(pk=email.pk).update(created_at=now - HOUR)
    take_samples(now)
    stored = _stored()
    before = _numbers(now)
    # Or the test would prove nothing about a number.
    empty = {name for name, values in before.items() if not any(values.values())}
    assert empty <= {"emails_counted_today"}, empty
    assert len(before) == 16

    delete_account(account, actor=account)

    after = _numbers(now)
    assert {name for name in before if before[name] != after[name]} == {
        *("webhook_events_waiting", "emails_waiting", "oldest_email_age"),
        *OF_THE_EVENTS,
    }
    # An hour that ended is read once. The tries of a rating event go with the
    # player, but the hour that is stored does not move.
    take_samples(now)
    assert {metric for metric, *_ in stored} >= OF_THE_EVENTS
    assert _stored() == stored
