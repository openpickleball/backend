"""The samples behind the Activity tab: Audit Events by day, and the review
queues (#814, ADR 0165: OD3, OD7, OD8, OD21). Made-up data only."""

import logging
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.audit.services import record_event
from apps.operations import registry, review_queues
from apps.operations.audit_groups import GROUPS, LEFT_OUT, AuditGroup
from apps.operations.collectors import (
    AUDIT_ACTIONS,
    AUDIT_EVENTS,
    QUESTIONS_OVERDUE,
    QUEUE_CLOSE_TIME,
    QUEUE_CLOSED,
    QUEUE_OLDEST,
    QUEUE_WAITING,
)
from apps.operations.models import DailySample, Sample
from apps.operations.registry import Cadence, Collector, Combine, Reading, Unit
from apps.operations.review_queues import QUEUES, ReviewQueue
from apps.operations.services import take_samples
from apps.operations.tests.queue_records import make_item
from apps.operations.tests.registering import restored_registry

pytestmark = pytest.mark.django_db

NOW = datetime(2026, 12, 27, 12, 3, tzinfo=UTC)
MIDNIGHT = datetime(2026, 12, 27, tzinfo=UTC)
DAY = timedelta(days=1)
SECRET = "made-up secret detail"

each_queue = pytest.mark.parametrize("queue", QUEUES, ids=lambda queue: queue.slug)


@pytest.fixture
def account() -> User:
    made: User = UserFactory.create()
    return made


@pytest.fixture
def only_ours() -> Iterator[None]:
    """No other collector runs."""
    mine = {AUDIT_EVENTS.name, QUESTIONS_OVERDUE.name}
    for metrics in (QUEUE_WAITING, QUEUE_CLOSED):
        mine |= {metric.name for metric in metrics.values()}
    kept = [_collector(name) for name in sorted(mine - {QUESTIONS_OVERDUE.name})]
    with restored_registry(empty=True):
        registry._collectors.extend(kept)
        yield


def _collector(name: str) -> Collector:
    [found] = [
        one for one in registry.collectors() if name in {m.name for m in one.metrics}
    ]
    return found


def _read(name: str, at: datetime) -> list[Reading]:
    return list(_collector(name).read(at))


def _event(account: User, action: AuditAction, at: datetime) -> None:
    # The rows are append-only, so the time goes in with the row.
    event = record_event(action=action, target=account, actor=account, reason=SECRET)
    AuditEvent.objects.bulk_create(
        [
            AuditEvent(
                created_at=at,
                action=action,
                actor_user=account,
                target_content_type=event.target_content_type,
                target_object_id=event.target_object_id,
                reason=SECRET,
            )
        ]
    )


# Audit Events


def test_od8_audit_events_are_counted_by_day_and_only_after_it() -> None:
    for metric in (AUDIT_EVENTS, AUDIT_ACTIONS):
        assert metric.cadence is Cadence.DAY
        assert metric.finished
        assert metric.combine is Combine.TOTAL
        assert metric.seen_by == "audit.view_auditevent"
    assert AUDIT_EVENTS.labels == tuple(AuditGroup)
    assert AUDIT_ACTIONS.labels == tuple(GROUPS)
    assert AUDIT_ACTIONS.ranking
    assert not AUDIT_EVENTS.ranking


def test_the_events_of_one_day_by_group_and_action(account: User) -> None:
    day = MIDNIGHT - 5 * DAY
    for at in (day, day + DAY / 2, day + DAY - timedelta(microseconds=1)):
        _event(account, AuditAction.MATCH_CONFIRM, at)
    _event(account, AuditAction.MATCH_VOID, day)
    _event(account, AuditAction.ADMIN_ACTION, day)
    # Another day.
    _event(account, AuditAction.MATCH_CONFIRM, day - timedelta(microseconds=1))
    _event(account, AuditAction.MATCH_CONFIRM, day + DAY)

    found = _read(AUDIT_EVENTS.name, day)

    groups = {one.label: one.value for one in found if one.metric == AUDIT_EVENTS.name}
    assert groups == dict.fromkeys(AuditGroup, 0) | {"matches": 4, "staff": 1}
    actions = [one for one in found if one.metric == AUDIT_ACTIONS.name if one.value]
    assert sorted(actions, key=lambda one: one.label) == [
        Reading(AUDIT_ACTIONS.name, 1, "admin.action"),
        Reading(AUDIT_ACTIONS.name, 3, "match.confirm"),
        Reading(AUDIT_ACTIONS.name, 1, "match.void"),
    ]


def test_od7_the_actions_left_out_change_no_number(account: User) -> None:
    for action in LEFT_OUT:
        _event(account, action, MIDNIGHT - DAY)

    assert not any(one.value for one in _read(AUDIT_EVENTS.name, MIDNIGHT - DAY))


def test_od7_only_the_action_and_the_time_are_read(account: User) -> None:
    _event(account, AuditAction.MATCH_CONFIRM, MIDNIGHT - DAY)

    with CaptureQueriesContext(connection) as queries:
        _read(AUDIT_EVENTS.name, MIDNIGHT - DAY)

    [query] = queries
    named = {
        field.column
        for field in AuditEvent._meta.concrete_fields
        if f'"{field.column}"' in query["sql"]
    }
    assert named == {"action", "created_at"}
    assert "*)" in query["sql"]


@pytest.mark.usefixtures("only_ours")
def test_od21_a_day_without_events_is_zero(account: User) -> None:
    _event(account, AuditAction.WEBHOOK_DISABLE, MIDNIGHT - 2 * DAY)

    take_samples(NOW)

    def total(ago: int, group: str) -> float | None:
        row = DailySample.objects.get(
            metric=AUDIT_EVENTS.name, label=group, day=(MIDNIGHT - ago * DAY).date()
        )
        return row.total

    assert total(1, "webhooks") == 0
    assert total(2, "webhooks") == 1
    assert total(397, "webhooks") == 0
    [stored] = DailySample.objects.filter(metric=AUDIT_ACTIONS.name)
    assert (stored.label, stored.day) == ("webhook.disable", date(2026, 12, 25))


# The review queues


@each_queue
def test_the_metrics_of_a_queue(queue: ReviewQueue) -> None:
    hourly = [QUEUE_WAITING[queue.slug], QUEUE_OLDEST[queue.slug]]
    daily = [QUEUE_CLOSED[queue.slug], QUEUE_CLOSE_TIME[queue.slug]]

    assert {metric.seen_by for metric in (*hourly, *daily)} == {queue.seen_by}
    assert {(m.cadence, m.combine) for m in hourly} == {(Cadence.HOUR, Combine.HIGHEST)}
    assert {(m.cadence, m.combine) for m in daily} == {(Cadence.DAY, Combine.LAST)}
    assert [m.unit for m in (*hourly, *daily)] == [Unit.COUNT, Unit.SECONDS] * 2
    assert [m.name for m in (*hourly, *daily)] == [
        f"{queue.slug}_{name}"
        for name in ("waiting", "oldest_age", "closed", "close_time")
    ]


@each_queue
def test_the_samples_of_a_queue(queue: ReviewQueue) -> None:
    make_item(queue.slug, NOW - 2 * DAY)
    make_item(queue.slug, NOW - 3 * DAY, NOW - DAY)

    waiting = _read(QUEUE_WAITING[queue.slug].name, NOW)
    closed = _read(QUEUE_CLOSED[queue.slug].name, NOW)

    assert waiting[:2] == [
        Reading(QUEUE_WAITING[queue.slug].name, 1),
        Reading(QUEUE_OLDEST[queue.slug].name, 2 * 86400),
    ]
    # Too few for a median, which is then not known.
    assert closed == [Reading(QUEUE_CLOSED[queue.slug].name, 1)]

    for _ in range(4):
        make_item(queue.slug, NOW - 3 * DAY, NOW - DAY)
    assert _read(QUEUE_CLOSED[queue.slug].name, NOW) == [
        Reading(QUEUE_CLOSED[queue.slug].name, 5),
        Reading(QUEUE_CLOSE_TIME[queue.slug].name, 2 * 86400),
    ]


def test_the_overdue_questions_come_with_their_queue() -> None:
    assert QUESTIONS_OVERDUE.seen_by == "clubs.view_organizerverificationrequest"
    make_item("moderator_questions", NOW - 100 * DAY)
    make_item("moderator_questions", NOW - DAY)

    found = _read(QUESTIONS_OVERDUE.name, NOW)

    assert {one.metric: one.value for one in found} == {
        "moderator_questions_waiting": 2,
        "moderator_questions_oldest_age": 100 * 86400,
        "moderator_questions_overdue": 1,
    }


@pytest.mark.usefixtures("only_ours")
def test_od17_a_queue_that_fails_hides_only_itself(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    real = review_queues.waiting_and_oldest

    def read(queue: ReviewQueue, now: datetime) -> tuple[int, float]:
        if queue.slug == "rereviews":
            raise RuntimeError(SECRET)
        return real(queue, now)

    monkeypatch.setattr(review_queues, "waiting_and_oldest", read)
    with caplog.at_level(logging.WARNING):
        take_samples(NOW)

    stored = set(Sample.objects.values_list("metric", flat=True))
    names = {metric.name for metric in QUEUE_WAITING.values()}
    assert names - stored == {"rereviews_waiting"}
    assert SECRET not in caplog.text
