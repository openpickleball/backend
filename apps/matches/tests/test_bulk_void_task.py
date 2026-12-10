"""The moderator bulk void runs as a background task (#542, ADR 0125).

The match admin stores a ``BulkVoidRun`` when the moderator confirms and
queues ``run_bulk_void`` with the run's row id on commit. The task voids
the run's matches in parts, under a lock per scope, and the run records
exactly one ``match.bulk_void`` event when it finishes. Made-up data only.
"""

import logging
from collections.abc import Callable, Iterator
from datetime import date, timedelta
from itertools import count
from typing import Any

import pytest
from django.contrib.auth.models import Group, Permission
from django.core.cache import cache
from django.test import Client
from django.urls import reverse

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs.tests.factories import OrganizerMemberFactory
from apps.events.models import Event
from apps.matches import tasks, workflow
from apps.matches.models import (
    BulkVoidRun,
    BulkVoidScope,
    Match,
    MatchFormat,
    MatchStatus,
    SubmissionBatch,
)
from apps.matches.permissions import MODERATOR_GROUP
from apps.matches.services import record_match
from apps.matches.tests.factories import void_for_test
from apps.matches.workflow import (
    BulkVoidResult,
    start_submission_batch_void,
    start_submitter_void,
)
from apps.players.models import Player

pytestmark = pytest.mark.django_db

REASON = "Made-up reason: a compromised upload."
GAMES = ((11, 7), (11, 9))
FIRST_DAY = date(2026, 1, 1)


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def member(event: Event) -> User:
    account: User = UserFactory.create()
    OrganizerMemberFactory.create(organizer=event.organizer, account=account)
    return account


def _record(
    players: list[Player],
    day: int,
    event: Event,
    member: User,
    batch: SubmissionBatch | None = None,
) -> Match:
    return record_match(
        format=MatchFormat.SINGLES,
        team_a=players[:1],
        team_b=players[1:2],
        games=GAMES,
        played_on=FIRST_DAY + timedelta(days=day),
        event=event,
        submitted_by_user=member,
        submission_batch=batch,
    ).match


def _batch(
    players: list[Player], event: Event, member: User, size: int = 4, first: int = 0
) -> tuple[SubmissionBatch, list[Match]]:
    batch = SubmissionBatch.objects.create(submitted_by_user=member, event=event)
    return batch, [
        _record(players, first + n, event, member, batch) for n in range(size)
    ]


def _statuses(matches: list[Match]) -> set[str]:
    return set(
        Match.objects.filter(pk__in=[m.pk for m in matches]).values_list(
            "status", flat=True
        )
    )


def _bulk_events() -> list[AuditEvent]:
    return list(
        AuditEvent.objects.filter(action=AuditAction.MATCH_BULK_VOID).order_by("pk")
    )


def _counts(event: AuditEvent) -> dict[str, object]:
    after = event.after
    assert isinstance(after, dict)
    return {key: after[key] for key in ("voided", "skipped", "refused")}


def _clock_after(calls: int) -> Callable[[], float]:
    """A ``monotonic`` whose first ``calls`` readings are 0 and the rest
    far in the future, so a part stops after that many matches."""
    readings = count()

    def monotonic() -> float:
        return 0.0 if next(readings) < calls else 1e12

    return monotonic


# Queueing


def test_the_admin_queues_the_task_with_the_run_id_only_on_commit(
    client: Client,
    players: list[Player],
    event: Event,
    member: User,
    monkeypatch: pytest.MonkeyPatch,
    django_capture_on_commit_callbacks: Any,
) -> None:
    moderator: User = UserFactory.create(is_staff=True)
    moderator.groups.add(Group.objects.get(name=MODERATOR_GROUP))
    client.force_login(moderator)
    _, matches = _batch(players, event, member)
    sent: list[tuple[Any, ...]] = []
    monkeypatch.setattr(tasks.run_bulk_void, "delay", lambda *a: sent.append(a))

    with django_capture_on_commit_callbacks(execute=False) as callbacks:
        client.post(
            reverse("admin:matches_match_changelist"),
            {
                "action": "void_batch_selected",
                "_selected_action": [str(matches[0].pk)],
                "reason": REASON,
                "post": "yes",
            },
        )

    [run] = BulkVoidRun.objects.all()
    assert run.scope == BulkVoidScope.BATCH
    assert run.reason == REASON
    assert run.requested_by_id == moderator.pk
    assert run.last_match_id == matches[-1].pk
    assert run.finished_at is None
    assert sent == []
    assert _statuses(matches) == {MatchStatus.CONFIRMED}
    for callback in callbacks:
        callback()
    assert sent == [(run.pk,)]


def test_the_task_is_routed_to_the_default_queue() -> None:
    from django.conf import settings

    routes = settings.CELERY_TASK_ROUTES
    # Only the notice digest, which sends email, leaves default (#37).
    assert [pattern for pattern in routes if "apps.matches" in pattern] == [
        "apps.matches.tasks.send_notice_digests"
    ]
    assert settings.CELERY_TASK_DEFAULT_QUEUE == "default"
    assert tasks.run_bulk_void.name == "apps.matches.tasks.run_bulk_void"
    assert tasks.BULK_VOID_LOCK_SECONDS > tasks.BULK_VOID_TIME_LIMIT
    assert tasks.BULK_VOID_TIME_LIMIT < 3600
    assert tasks.BULK_VOID_PART_SECONDS < tasks.BULK_VOID_SOFT_TIME_LIMIT


# A run in the task


def test_a_run_finishes_in_the_task_with_one_bulk_void_event(
    moderator: User, players: list[Player], event: Event, member: User
) -> None:
    batch, matches = _batch(players, event, member)
    outside = _record(players, 9, event, member)
    run = start_submission_batch_void(batch, actor=moderator, reason=REASON)

    tasks.run_bulk_void.delay(run.pk)

    assert _statuses(matches) == {MatchStatus.VOIDED}
    assert _statuses([outside]) == {MatchStatus.CONFIRMED}
    [bulk] = _bulk_events()
    assert _counts(bulk) == {"voided": 4, "skipped": 0, "refused": 0}
    assert bulk.reason == REASON
    assert bulk.actor_user_id == moderator.pk
    assert bulk.target_object_id == str(batch.pk)
    run.refresh_from_db()
    assert run.finished_at is not None
    assert AuditEvent.objects.filter(action=AuditAction.MATCH_VOID).count() == 4


def test_a_repeated_task_voids_nothing_new_and_records_no_second_event(
    moderator: User, players: list[Player], event: Event, member: User
) -> None:
    batch, _matches = _batch(players, event, member)
    run = start_submission_batch_void(batch, actor=moderator, reason=REASON)
    tasks.run_bulk_void.delay(run.pk)

    tasks.run_bulk_void.delay(run.pk)

    [bulk] = _bulk_events()
    assert _counts(bulk) == {"voided": 4, "skipped": 0, "refused": 0}
    assert AuditEvent.objects.filter(action=AuditAction.MATCH_VOID).count() == 4
    assert workflow.run_bulk_void(run.pk) == BulkVoidResult(4, 0, 0)


def test_a_second_run_on_the_same_scope_skips_every_match(
    moderator: User, players: list[Player], event: Event, member: User
) -> None:
    batch, _matches = _batch(players, event, member)
    first = start_submission_batch_void(batch, actor=moderator, reason=REASON)
    tasks.run_bulk_void.delay(first.pk)
    second = start_submission_batch_void(batch, actor=moderator, reason=REASON)

    tasks.run_bulk_void.delay(second.pk)

    assert [_counts(e) for e in _bulk_events()] == [
        {"voided": 4, "skipped": 0, "refused": 0},
        {"voided": 0, "skipped": 4, "refused": 0},
    ]


def test_a_requester_no_longer_a_moderator_is_refused_inside_the_task(
    moderator: User, players: list[Player], event: Event, member: User
) -> None:
    batch, matches = _batch(players, event, member)
    void_for_test(matches[0])
    run = start_submission_batch_void(batch, actor=moderator, reason=REASON)
    moderator.user_permissions.remove(Permission.objects.get(codename="moderate_match"))

    tasks.run_bulk_void.delay(run.pk)

    assert _statuses(matches[1:]) == {MatchStatus.CONFIRMED}
    assert AuditEvent.objects.filter(action=AuditAction.MATCH_VOID).count() == 1
    [bulk] = _bulk_events()
    assert _counts(bulk) == {"voided": 0, "skipped": 1, "refused": 3}


def test_a_deactivated_requester_is_refused_inside_the_task(
    moderator: User, players: list[Player], event: Event, member: User
) -> None:
    batch, matches = _batch(players, event, member)
    run = start_submission_batch_void(batch, actor=moderator, reason=REASON)
    User.objects.filter(pk=moderator.pk).update(is_active=False)

    tasks.run_bulk_void.delay(run.pk)

    assert _statuses(matches) == {MatchStatus.CONFIRMED}
    [bulk] = _bulk_events()
    assert _counts(bulk) == {"voided": 0, "skipped": 0, "refused": 4}


def test_a_run_stopped_partway_finishes_when_run_again(
    moderator: User,
    players: list[Player],
    event: Event,
    member: User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    batch, matches = _batch(players, event, member)
    run = start_submission_batch_void(batch, actor=moderator, reason=REASON)
    monkeypatch.setattr(workflow, "monotonic", _clock_after(2))

    assert workflow.run_bulk_void(run.pk, deadline=1.0) is None

    run.refresh_from_db()
    assert run.finished_at is None
    assert (run.voided, run.done_through_match_id) == (2, matches[1].pk)
    assert _bulk_events() == []
    assert _statuses(matches[2:]) == {MatchStatus.CONFIRMED}

    assert workflow.run_bulk_void(run.pk) == BulkVoidResult(4, 0, 0)
    [bulk] = _bulk_events()
    assert _counts(bulk) == {"voided": 4, "skipped": 0, "refused": 0}


def test_a_part_that_reaches_its_time_queues_the_next_part(
    moderator: User,
    players: list[Player],
    event: Event,
    member: User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    batch, matches = _batch(players, event, member)
    run = start_submission_batch_void(batch, actor=moderator, reason=REASON)
    parts: list[int] = []
    original = workflow.run_bulk_void

    def one_match_per_part(
        run_id: int, *, deadline: float | None = None
    ) -> BulkVoidResult | None:
        parts.append(run_id)
        monkeypatch.setattr(workflow, "monotonic", _clock_after(1))
        return original(run_id, deadline=1.0)

    monkeypatch.setattr(workflow, "run_bulk_void", one_match_per_part)

    tasks.run_bulk_void.delay(run.pk)

    # One match per part; the last part finds none left after its match
    # and finishes.
    assert parts == [run.pk] * 4
    assert _statuses(matches) == {MatchStatus.VOIDED}
    [bulk] = _bulk_events()
    assert _counts(bulk) == {"voided": 4, "skipped": 0, "refused": 0}
    assert cache.get(tasks.bulk_void_lock_key(run)) is None


def test_a_soft_time_limit_queues_the_next_part(
    moderator: User,
    players: list[Player],
    event: Event,
    member: User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from celery.exceptions import SoftTimeLimitExceeded

    batch, matches = _batch(players, event, member)
    run = start_submission_batch_void(batch, actor=moderator, reason=REASON)
    original = workflow._void_as_moderator
    calls = count()

    def stop_on_the_second(match: Match, **kwargs: Any) -> None:
        if next(calls) == 1:
            raise SoftTimeLimitExceeded
        original(match, **kwargs)

    monkeypatch.setattr(workflow, "_void_as_moderator", stop_on_the_second)

    tasks.run_bulk_void.delay(run.pk)

    assert _statuses(matches) == {MatchStatus.VOIDED}
    [bulk] = _bulk_events()
    assert _counts(bulk) == {"voided": 4, "skipped": 0, "refused": 0}
    assert AuditEvent.objects.filter(action=AuditAction.MATCH_VOID).count() == 4


def test_a_held_scope_lock_queues_the_part_again_and_voids_nothing(
    moderator: User,
    players: list[Player],
    event: Event,
    member: User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    batch, matches = _batch(players, event, member)
    run = start_submission_batch_void(batch, actor=moderator, reason=REASON)
    cache.add(tasks.bulk_void_lock_key(run), "another run", timeout=60)
    queued: list[dict[str, Any]] = []
    monkeypatch.setattr(
        tasks.run_bulk_void, "apply_async", lambda **kw: queued.append(kw)
    )

    tasks.run_bulk_void.apply(args=(run.pk,))

    assert queued == [
        {"args": (run.pk,), "countdown": tasks.BULK_VOID_LOCK_WAIT_SECONDS}
    ]
    assert _statuses(matches) == {MatchStatus.CONFIRMED}
    assert _bulk_events() == []
    assert cache.get(tasks.bulk_void_lock_key(run)) == "another run"


def test_a_run_waiting_on_its_lock_is_not_swept(
    moderator: User,
    players: list[Player],
    event: Event,
    member: User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from django.utils import timezone

    batch, _matches = _batch(players, event, member)
    run = start_submission_batch_void(batch, actor=moderator, reason=REASON)
    BulkVoidRun.objects.filter(pk=run.pk).update(
        progressed_at=timezone.now() - workflow.BULK_VOID_STALLED_AFTER
    )
    cache.add(tasks.bulk_void_lock_key(run), "another run", timeout=60)
    monkeypatch.setattr(tasks.run_bulk_void, "apply_async", lambda **kw: None)

    tasks.run_bulk_void.apply(args=(run.pk,))

    assert workflow.stalled_bulk_void_runs() == []


def test_the_lock_names_the_submitter_whatever_the_date(
    moderator: User, players: list[Player], event: Event, member: User
) -> None:
    batch, matches = _batch(players, event, member)
    since = matches[0].created_at.date()
    by_batch = start_submission_batch_void(batch, actor=moderator, reason=REASON)
    first = start_submitter_void(
        member, recorded_since=since, actor=moderator, reason=REASON
    )
    later = start_submitter_void(
        member,
        recorded_since=since + timedelta(days=1),
        actor=moderator,
        reason=REASON,
    )

    assert tasks.bulk_void_lock_key(first) == tasks.bulk_void_lock_key(later)
    assert tasks.bulk_void_lock_key(first) != tasks.bulk_void_lock_key(by_batch)
    assert str(member.pk) in tasks.bulk_void_lock_key(first)


def test_matches_recorded_after_the_run_is_queued_are_left(
    moderator: User, players: list[Player], event: Event, member: User
) -> None:
    batch, matches = _batch(players, event, member)
    run = start_submission_batch_void(batch, actor=moderator, reason=REASON)
    late = _record(players, 7, event, member, batch)

    tasks.run_bulk_void.delay(run.pk)

    assert _statuses(matches) == {MatchStatus.VOIDED}
    assert _statuses([late]) == {MatchStatus.CONFIRMED}


def test_a_submitter_run_finishes_in_the_task(
    moderator: User, players: list[Player], event: Event, member: User
) -> None:
    _, matches = _batch(players, event, member)
    single = _record(players, 5, event, member)
    run = start_submitter_void(
        member,
        recorded_since=matches[0].created_at.date(),
        actor=moderator,
        reason=REASON,
    )

    tasks.run_bulk_void.delay(run.pk)

    assert _statuses([*matches, single]) == {MatchStatus.VOIDED}
    [bulk] = _bulk_events()
    assert bulk.target_object_id == str(member.pk)
    assert _counts(bulk) == {"voided": 5, "skipped": 0, "refused": 0}


def test_the_change_page_shows_the_run_without_names(
    client: Client, players: list[Player], event: Event, member: User
) -> None:
    moderator: User = UserFactory.create(is_staff=True)
    moderator.groups.add(Group.objects.get(name=MODERATOR_GROUP))
    batch, matches = _batch(players, event, member)
    run = start_submission_batch_void(batch, actor=moderator, reason=REASON)
    client.force_login(moderator)
    url = reverse("admin:matches_match_change", args=[matches[0].pk])

    queued = client.get(url).content.decode()
    tasks.run_bulk_void.delay(run.pk)
    finished = client.get(url).content.decode()

    assert f"Bulk void run {run.pk}, upload batch, queued or running" in queued
    assert f"Bulk void run {run.pk}, upload batch, finished" in finished
    assert "4 voided, 0 already voided, 0 refused" in finished
    # The page header names the signed-in moderator; nothing else may.
    for secret in (member.email, REASON):
        assert secret not in finished
    for player in players:
        assert player.display_name not in finished


# Failures in a worker


class _WorkerTask:
    """Stands in for the bound task in a worker: not eager, with a retry
    that records its arguments and raises like Celery's."""

    class Retry(Exception):
        pass

    def __init__(self, retries: int) -> None:
        self.request = type("Request", (), {"is_eager": False, "retries": retries})()
        self.retried: list[dict[str, Any]] = []

    def retry(self, **kwargs: Any) -> Exception:
        self.retried.append(kwargs)
        return self.Retry()


def _fail_with_text(run_id: int, *, deadline: float | None = None) -> None:
    raise ValueError("Made-up original error text")


def test_an_error_in_a_worker_is_retried_with_fixed_text(
    moderator: User,
    players: list[Player],
    event: Event,
    member: User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    batch, _matches = _batch(players, event, member)
    run = start_submission_batch_void(batch, actor=moderator, reason=REASON)
    monkeypatch.setattr(workflow, "run_bulk_void", _fail_with_text)
    task = _WorkerTask(retries=0)

    with pytest.raises(_WorkerTask.Retry):
        tasks._run_bulk_void(task, run.pk)  # type: ignore[arg-type]

    [retry] = task.retried
    assert isinstance(retry["exc"], tasks.BulkVoidFailed)
    assert str(retry["exc"]) == f"Bulk void run {run.pk} failed (ValueError)."
    assert cache.get(tasks.bulk_void_lock_key(run)) is None


def test_the_last_failure_carries_no_original_error(
    moderator: User,
    players: list[Player],
    event: Event,
    member: User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    batch, _matches = _batch(players, event, member)
    run = start_submission_batch_void(batch, actor=moderator, reason=REASON)
    monkeypatch.setattr(workflow, "run_bulk_void", _fail_with_text)
    task = _WorkerTask(retries=tasks.BULK_VOID_MAX_RETRIES)

    with pytest.raises(tasks.BulkVoidFailed) as raised:
        tasks._run_bulk_void(task, run.pk)  # type: ignore[arg-type]

    assert task.retried == []
    assert raised.value.__cause__ is None
    assert raised.value.__context__ is None
    assert "Made-up original" not in str(raised.value)


# The sweep


def test_the_sweep_queues_a_stalled_run_again_and_finishes_it(
    moderator: User, players: list[Player], event: Event, member: User
) -> None:
    from django.utils import timezone

    batch, matches = _batch(players, event, member)
    stalled = start_submission_batch_void(batch, actor=moderator, reason=REASON)
    BulkVoidRun.objects.filter(pk=stalled.pk).update(
        progressed_at=timezone.now() - workflow.BULK_VOID_STALLED_AFTER
    )
    other, _others = _batch(players, event, member, first=20)
    fresh = start_submission_batch_void(other, actor=moderator, reason=REASON)

    assert tasks.sweep_bulk_void_runs() == 1

    assert _statuses(matches) == {MatchStatus.VOIDED}
    stalled.refresh_from_db()
    fresh.refresh_from_db()
    assert stalled.finished_at is not None
    assert fresh.finished_at is None
    # Finished runs and runs it just queued are left alone.
    assert tasks.sweep_bulk_void_runs() == 0


def test_a_broker_error_when_queueing_is_logged_by_id_only(
    moderator: User,
    players: list[Player],
    event: Event,
    member: User,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    django_capture_on_commit_callbacks: Any,
) -> None:
    batch, _matches = _batch(players, event, member)
    run = start_submission_batch_void(batch, actor=moderator, reason=REASON)

    def broker_down(*args: object) -> None:
        raise OSError("Made-up broker text")

    monkeypatch.setattr(tasks.run_bulk_void, "delay", broker_down)

    with (
        caplog.at_level(logging.ERROR, logger="apps.matches.tasks"),
        django_capture_on_commit_callbacks(execute=True),
    ):
        tasks.queue_bulk_void(run)

    messages = [record.getMessage() for record in caplog.records]
    assert messages == [f"Bulk void run {run.pk} could not be queued (OSError)."]
    assert all(record.exc_info is None for record in caplog.records)


def test_the_notices_of_a_failed_upload_are_queued_once_when_the_run_finishes(
    moderator: User,
    players: list[Player],
    event: Event,
    member: User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    batch, _matches = _batch(players, event, member)
    run = start_submission_batch_void(batch, actor=moderator, reason=REASON)
    BulkVoidRun.objects.filter(pk=run.pk).update(notice_batch_ids=[batch.pk])
    scheduled: list[int] = []
    monkeypatch.setattr(workflow, "schedule_batch_notices", scheduled.append)

    tasks.run_bulk_void.delay(run.pk)
    tasks.run_bulk_void.delay(run.pk)

    assert scheduled == [batch.pk]
