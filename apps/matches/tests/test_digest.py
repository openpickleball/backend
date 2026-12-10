"""The match notice digest (#37, ADR 0127).

Match notices no longer send an email each. A notice stores one digest
entry per Account, kind, and match, and still makes the in-app
notification and push at once. The hourly digest task sends each Account
one email listing what is still true, within the daily send budget, and
deletes the entries in the transaction that queues it. Made-up data only.
"""

import logging
from collections.abc import Callable, Iterator
from datetime import date
from typing import Any
from unittest import mock

import pytest
from celery.exceptions import SoftTimeLimitExceeded
from celery.schedules import crontab
from django.conf import settings
from django.core import mail
from django.core.cache import cache
from django.test import TestCase, override_settings

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.clubs.models import OrganizerMember
from apps.clubs.tests.factories import OrganizerMemberFactory, verified_organizer
from apps.emails import budget
from apps.emails.services import queue_email
from apps.emails.tests.hygiene import assert_clean_message
from apps.events.models import Event
from apps.events.tests.factories import EventFactory
from apps.matches import digest, tasks
from apps.matches.models import (
    Match,
    MatchFormat,
    NoticeDigestEntry,
    NoticeKind,
    Team,
)
from apps.matches.services import record_match
from apps.matches.tests.conftest import WORKFLOW_GAMES, WORKFLOW_PLAYED_ON
from apps.matches.tests.digest import run_digests
from apps.matches.tests.factories import void_for_test
from apps.matches.workflow import dispute_match, withdraw_dispute
from apps.notifications import tasks as notification_tasks
from apps.notifications.models import Notification
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory
from config import celery_app

pytestmark = [pytest.mark.django_db, pytest.mark.digest_waits]

Capture = Callable[..., Any]
DIGEST = "Updates on your matches on OPEN"
SEVERAL_RECORDED = "Matches you played in were recorded on OPEN"
SEVERAL_REQUESTS = "Matches waiting for your confirmation on OPEN"
DAY = date(2026, 12, 10)
NEXT_DAY = date(2026, 12, 11)


@pytest.fixture(autouse=True)
def _day(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(budget, "_today", lambda: DAY)


@pytest.fixture
def pushes() -> Iterator[mock.MagicMock]:
    with mock.patch.object(notification_tasks.send_push, "delay") as patched:
        yield patched


@pytest.fixture
def member(event: Event) -> User:
    account: User = UserFactory.create()
    OrganizerMemberFactory.create(organizer=event.organizer, account=account)
    return account


def _record(
    event: Event, member: User, team_a: list[Player], team_b: list[Player]
) -> Match:
    """Record an Event match and run its notice callbacks, as a commit
    would."""
    with TestCase.captureOnCommitCallbacks(execute=True):
        return record_match(
            format=MatchFormat.DOUBLES,
            team_a=team_a,
            team_b=team_b,
            games=WORKFLOW_GAMES,
            played_on=WORKFLOW_PLAYED_ON,
            submitted_by_user=member,
            event=event,
        ).match


def _committed[T](change: Callable[..., T], *args: Any, **kwargs: Any) -> T:
    """Run a workflow change and its on_commit callbacks."""
    with TestCase.captureOnCommitCallbacks(execute=True):
        return change(*args, **kwargs)


def _new_players(count: int) -> list[Player]:
    return [PlayerFactory.create() for _ in range(count)]


def _ten_matches(event: Event, member: User, me: Player) -> list[Match]:
    """Ten matches with ``me`` and new partners and opponents each time."""
    matches = []
    for _ in range(10):
        partner, *others = _new_players(3)
        matches.append(_record(event, member, [me, partner], others))
    return matches


def _subjects() -> dict[str, list[str]]:
    sent: dict[str, list[str]] = {}
    for message in mail.outbox:
        [to] = message.to
        sent.setdefault(to, []).append(str(message.subject))
    return sent


def _to(account: User) -> list[Any]:
    return [message for message in mail.outbox if message.to == [account.email]]


def _html(message: Any) -> str:
    [(html, mimetype)] = message.alternatives
    assert mimetype == "text/html"
    return str(html)


def _used() -> int:
    return int(cache.get(budget.counter_key(DAY)) or 0)


# Criterion 2: a notice stores entries and sends no email.


def test_a_notice_queues_no_email_and_notifies_at_once(
    event: Event,
    member: User,
    players: list[Player],
    pushes: mock.MagicMock,
) -> None:
    match = _record(event, member, players[:2], players[2:])

    assert mail.outbox == []
    entries = NoticeDigestEntry.objects.filter(match=match)
    assert {(e.account_id, e.kind, e.team) for e in entries} == {
        (players[0].account_id, NoticeKind.MATCH_RECORDED, Team.A),
        (players[1].account_id, NoticeKind.MATCH_RECORDED, Team.A),
        (players[2].account_id, NoticeKind.MATCH_RECORDED, Team.B),
        (players[3].account_id, NoticeKind.MATCH_RECORDED, Team.B),
    }
    assert Notification.objects.filter(match=match).count() == 4
    pushes.assert_called_once()


def test_a_repeated_notice_stores_one_entry(
    event: Event, member: User, players: list[Player]
) -> None:
    from apps.matches import notices

    match = _record(event, member, players[:2], players[2:])
    notices.send_recorded_notice(match.pk)
    notices.send_recorded_notice(match.pk)

    assert NoticeDigestEntry.objects.filter(match=match).count() == 4


# Criterion 1: one email for many notices.


def test_ten_recorded_matches_send_one_email(event: Event, member: User) -> None:
    [me] = _new_players(1)
    matches = _ten_matches(event, member, me)
    assert mail.outbox == []

    result = run_digests()

    [message] = _to(me.account)
    assert message.subject == SEVERAL_RECORDED
    for match in matches:
        assert str(match.public_code) in message.body
    assert_clean_message(message)
    assert result.sent == len(mail.outbox)
    assert not NoticeDigestEntry.objects.exists()


def test_ten_trial_matches_send_one_confirmation_request() -> None:
    trial_event: Event = EventFactory.create(organizer=verified_organizer(trial=True))
    submitter: User = UserFactory.create()
    OrganizerMemberFactory.create(organizer=trial_event.organizer, account=submitter)
    [me] = _new_players(1)
    matches = _ten_matches(trial_event, submitter, me)

    run_digests()

    [message] = _to(me.account)
    assert message.subject == SEVERAL_REQUESTS
    for match in matches:
        assert str(match.public_code) in message.body


def test_mixed_notices_send_one_digest(
    event: Event,
    member: User,
    players: list[Player],
) -> None:
    disputed = _record(event, member, players[:2], players[2:])
    _committed(dispute_match, disputed, actor=players[0].account)

    run_digests()

    # Team B: recorded, then disputed by team A. Team A: recorded only.
    [message] = _to(players[2].account)
    assert message.subject == DIGEST
    code = str(disputed.public_code)
    for body in (message.body, _html(message)):
        assert body.count(code) >= 2
        assert "disputed" in body
        assert "recorded" in body
        assert "7-11, 11-9, 4-11" in body
    assert_clean_message(message)
    assert [m.subject for m in _to(players[0].account)] == [
        "A match you played in was recorded on OPEN"
    ]


def test_an_organizer_member_gets_one_digest_for_two_disputes(
    event: Event, member: User
) -> None:
    first, second = _new_players(4), _new_players(4)
    one = _record(event, member, first[:2], first[2:])
    two = _record(event, member, second[:2], second[2:])
    run_digests()
    mail.outbox.clear()

    _committed(dispute_match, one, actor=first[0].account)
    _committed(dispute_match, two, actor=second[0].account)
    assert {e.team for e in NoticeDigestEntry.objects.filter(account=member)} == {""}
    run_digests()

    [message] = _to(member)
    assert message.subject == DIGEST
    assert str(one.public_code) in message.body
    assert str(two.public_code) in message.body
    assert "team A first" in message.body


# Criterion 3: the digest share of the budget.


def _four_players_waiting(event: Event, member: User) -> list[Player]:
    players = _new_players(4)
    _record(event, member, players[:2], players[2:])
    return players


@override_settings(EMAIL_DAILY_BUDGET=3, EMAIL_DIGEST_RESERVE=1)
def test_digests_stop_at_the_budget_less_the_reserve(
    event: Event, member: User, caplog: pytest.LogCaptureFixture
) -> None:
    _four_players_waiting(event, member)

    with caplog.at_level(logging.WARNING, logger="apps.emails.budget"):
        result = run_digests()
        again = run_digests()

    assert len(mail.outbox) == 2
    assert (result.sent, result.deferred) == (2, 2)
    assert (again.sent, again.deferred) == (0, 2)
    assert NoticeDigestEntry.objects.count() == 2
    assert _used() == 2
    deferred = [m for m in caplog.messages if m.startswith("Email digests deferred")]
    assert deferred == [
        "Email digests deferred: 2 accounts waiting, 2 of 3 daily sends used."
    ]


@override_settings(EMAIL_DAILY_BUDGET=3, EMAIL_DIGEST_RESERVE=1)
def test_deferred_digests_send_on_the_next_day(
    event: Event, member: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    players = _four_players_waiting(event, member)
    run_digests()
    assert len(mail.outbox) == 2

    monkeypatch.setattr(budget, "_today", lambda: NEXT_DAY)
    result = run_digests()

    assert result.sent == 2
    assert not NoticeDigestEntry.objects.exists()
    assert _subjects() == {
        p.account.email: ["A match you played in was recorded on OPEN"] for p in players
    }


@override_settings(EMAIL_DAILY_BUDGET=3, EMAIL_DIGEST_RESERVE=1)
def test_the_oldest_waiting_account_goes_first(event: Event, member: User) -> None:
    first = _four_players_waiting(event, member)
    _four_players_waiting(event, member)

    run_digests()

    assert set(_subjects()) == {p.account.email for p in first[:2]}


# Criterion 4: other emails never wait.


@override_settings(EMAIL_DAILY_BUDGET=3, EMAIL_DIGEST_RESERVE=1)
def test_a_password_reset_still_sends_at_the_budget(
    event: Event,
    member: User,
    django_capture_on_commit_callbacks: Capture,
) -> None:
    from django.core.mail import EmailMessage

    _four_players_waiting(event, member)
    run_digests()
    for _ in range(3):
        budget.count_send()
    assert _used() == 5
    mail.outbox.clear()

    with django_capture_on_commit_callbacks(execute=True):
        queue_email(
            EmailMessage(
                "Made-up reset",
                "Made-up body",
                "OPEN <noreply@example.org>",
                ["reset-recipient@example.org"],
            ),
            template="account/email/password_reset_key",
        )

    assert [m.to for m in mail.outbox] == [["reset-recipient@example.org"]]
    assert _used() == 6
    assert NoticeDigestEntry.objects.count() == 2


# Criterion 7: a cache error defers digests.


def test_a_cache_error_defers_every_digest(event: Event, member: User) -> None:
    _four_players_waiting(event, member)

    with mock.patch.object(budget, "reserve_digest_send", return_value=False):
        result = run_digests()

    assert mail.outbox == []
    assert result.deferred == 4
    assert NoticeDigestEntry.objects.count() == 4


# Criterion 8: idempotent and one run at a time.


def test_running_twice_sends_once(event: Event, member: User) -> None:
    _four_players_waiting(event, member)

    run_digests()
    second = run_digests()

    assert len(mail.outbox) == 4
    assert second.sent == 0


def test_a_run_waits_while_another_holds_the_lock(event: Event, member: User) -> None:
    _four_players_waiting(event, member)
    cache.add(digest.LOCK_KEY, "another-run", 60)

    result = run_digests()

    assert mail.outbox == []
    assert result == digest.DigestRun(sent=0, deferred=0, dropped=0, busy=True)
    assert NoticeDigestEntry.objects.count() == 4
    assert cache.get(digest.LOCK_KEY) == "another-run"


def test_the_lock_is_released_after_a_run(event: Event, member: User) -> None:
    _four_players_waiting(event, member)

    run_digests()

    assert cache.get(digest.LOCK_KEY) is None


def test_entries_another_run_took_are_not_sent_again(
    event: Event, member: User
) -> None:
    _four_players_waiting(event, member)
    reserve = budget.reserve_digest_send

    def taken_meanwhile() -> bool:
        NoticeDigestEntry.objects.all().delete()
        return reserve()

    with mock.patch.object(budget, "reserve_digest_send", taken_meanwhile):
        result = run_digests()

    assert mail.outbox == []
    assert result.sent == 0
    assert _used() == 0


def test_a_failed_queue_keeps_the_entries_and_gives_the_send_back(
    event: Event, member: User, caplog: pytest.LogCaptureFixture
) -> None:
    _four_players_waiting(event, member)

    with (
        mock.patch.object(digest, "queue_email", side_effect=RuntimeError("x")),
        caplog.at_level(logging.WARNING, logger="apps.matches.digest"),
    ):
        result = run_digests()

    assert result.sent == 0
    assert NoticeDigestEntry.objects.count() == 4
    assert _used() == 0
    failures = [m for m in caplog.messages if m.startswith("Could not send")]
    assert len(failures) == 4
    for message in failures:
        assert message.startswith("Could not send the notice digest for account ")
        assert message.endswith("(RuntimeError).")


def test_the_soft_time_limit_stops_the_run_and_gives_the_send_back(
    event: Event, member: User
) -> None:
    _four_players_waiting(event, member)

    with (
        mock.patch.object(digest, "queue_email", side_effect=SoftTimeLimitExceeded),
        pytest.raises(SoftTimeLimitExceeded),
    ):
        run_digests()

    assert NoticeDigestEntry.objects.count() == 4
    assert _used() == 0
    assert cache.get(digest.LOCK_KEY) is None


# Criterion 9: stale entries are dropped without email.


def test_a_voided_match_drops_its_recorded_entries(
    event: Event, member: User, players: list[Player]
) -> None:
    match = _record(event, member, players[:2], players[2:])
    void_for_test(match)

    result = run_digests()

    assert mail.outbox == []
    assert result.dropped == 4
    assert not NoticeDigestEntry.objects.exists()
    assert _used() == 0


def test_an_inactive_account_gets_nothing(
    event: Event, member: User, players: list[Player]
) -> None:
    _record(event, member, players[:2], players[2:])
    account = players[3].account
    account.is_active = False
    account.save(update_fields=["is_active"])

    run_digests()

    assert account.email not in _subjects()
    assert len(mail.outbox) == 3
    assert not NoticeDigestEntry.objects.exists()


def test_a_withdrawn_dispute_is_dropped(
    event: Event, member: User, players: list[Player]
) -> None:
    match = _record(event, member, players[:2], players[2:])
    run_digests()
    mail.outbox.clear()
    _committed(dispute_match, match, actor=players[0].account)
    assert NoticeDigestEntry.objects.filter(kind=NoticeKind.MATCH_DISPUTED).exists()

    _committed(withdraw_dispute, match, actor=players[0].account)
    run_digests()

    assert mail.outbox == []
    assert not NoticeDigestEntry.objects.exists()


def test_a_removed_member_gets_no_dispute_notice(
    event: Event, member: User, players: list[Player]
) -> None:
    match = _record(event, member, players[:2], players[2:])
    run_digests()
    mail.outbox.clear()
    _committed(dispute_match, match, actor=players[0].account)
    assert NoticeDigestEntry.objects.filter(account=member).exists()

    OrganizerMember.objects.filter(account=member).delete()
    run_digests()

    assert member.email not in _subjects()
    assert not NoticeDigestEntry.objects.filter(account=member).exists()


def test_a_stale_entry_leaves_the_rest_of_the_digest(
    event: Event, member: User, players: list[Player]
) -> None:
    kept = _record(event, member, players[:2], players[2:])
    others = _new_players(2)
    gone = _record(event, member, players[:2], others)
    void_for_test(gone)

    result = run_digests()

    [message] = _to(players[0].account)
    assert str(kept.public_code) in message.body
    assert str(gone.public_code) not in message.body
    # The voided match's four players: two also had the kept match.
    assert result.dropped == 4


# The task.


def test_the_task_routes_to_the_email_queue() -> None:
    name = "apps.matches.tasks.send_notice_digests"
    route = celery_app.amqp.router.route({}, name)
    assert route["queue"].name == "email"
    assert celery_app.tasks[name].name == tasks.send_notice_digests.name


def test_the_task_has_limits_under_the_visibility_timeout() -> None:
    task = tasks.send_notice_digests
    visibility = settings.CELERY_BROKER_TRANSPORT_OPTIONS["visibility_timeout"]
    assert task.soft_time_limit == digest.SOFT_TIME_LIMIT
    assert task.time_limit == digest.TIME_LIMIT
    assert digest.SOFT_TIME_LIMIT < digest.TIME_LIMIT < visibility
    assert digest.TIME_LIMIT < digest.LOCK_SECONDS


def test_beat_runs_the_digest_every_hour() -> None:
    entry = settings.CELERY_BEAT_SCHEDULE["send-notice-digests"]
    assert entry["task"] == "apps.matches.tasks.send_notice_digests"
    assert entry["options"] == {"expire_seconds": 3600}
    assert entry["schedule"] == crontab(minute=5)


def test_the_task_returns_counts_only(event: Event, member: User) -> None:
    _four_players_waiting(event, member)

    result = tasks.send_notice_digests()

    assert result == {"sent": 4, "deferred": 0, "dropped": 0, "busy": False}
