"""Review fixes for the notice digest (#37, ADR 0127).

Each entry is checked again by the exact rule its notice used: a dispute
notice goes to the team that did not open the dispute, also after the
opener withdrew; a confirmation request stops once the recipient's team
confirmed; a hold notice stops once the recipient's side vouched on
every open hold. A notice stored again while a run works stays for the
next run. One entry that cannot be built holds back only itself, and a
database error on one Account never stops the run. A cache error is not
a budget deferral. Made-up data only.
"""

import logging
from datetime import date
from typing import Any

import pytest
from celery.exceptions import SoftTimeLimitExceeded
from django.core import mail
from django.core.cache import cache
from django.db import OperationalError, connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from redis.exceptions import ConnectionError as RedisConnectionError

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.clubs.tests.factories import OrganizerMemberFactory, verified_organizer
from apps.emails import budget
from apps.events.models import Event
from apps.events.tests.factories import EventFactory
from apps.matches import digest, notices
from apps.matches.models import Match, MatchFormat, NoticeDigestEntry, NoticeKind
from apps.matches.services import record_match
from apps.matches.tests.conftest import WORKFLOW_GAMES, WORKFLOW_PLAYED_ON
from apps.matches.tests.digest import run_digests
from apps.matches.tests.factories import void_for_test
from apps.matches.workflow import (
    confirm_match,
    dispute_match,
    vouch_for_match,
    withdraw_dispute,
)
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory

pytestmark = [pytest.mark.django_db, pytest.mark.digest_waits]

DAY = date(2026, 12, 10)
REQUESTS = "Matches waiting for your confirmation on OPEN"
REQUEST = "A match is waiting for your confirmation on OPEN"


@pytest.fixture(autouse=True)
def _day(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(budget, "_today", lambda: DAY)


@pytest.fixture
def member(event: Event) -> User:
    account: User = UserFactory.create()
    OrganizerMemberFactory.create(organizer=event.organizer, account=account)
    return account


def _record(
    event: Event,
    submitter: User,
    players: list[Player],
    games: tuple[tuple[int, int], ...] = WORKFLOW_GAMES,
) -> Match:
    with TestCase.captureOnCommitCallbacks(execute=True):
        return record_match(
            format=MatchFormat.DOUBLES,
            team_a=players[:2],
            team_b=players[2:],
            games=games,
            played_on=WORKFLOW_PLAYED_ON,
            submitted_by_user=submitter,
            event=event,
        ).match


def _self_reported(players: list[Player], games: tuple[tuple[int, int], ...]) -> Match:
    with TestCase.captureOnCommitCallbacks(execute=True):
        return record_match(
            format=MatchFormat.DOUBLES,
            team_a=players[:2],
            team_b=players[2:],
            games=games,
            played_on=WORKFLOW_PLAYED_ON,
            submitted_by_user=players[0].account,
        ).match


def _committed(change: Any, *args: Any, **kwargs: Any) -> Any:
    with TestCase.captureOnCommitCallbacks(execute=True):
        return change(*args, **kwargs)


def _told() -> set[str]:
    return {message.to[0] for message in mail.outbox}


def _used() -> int:
    return int(cache.get(budget.counter_key(DAY)) or 0)


# Item 1: the opener's team stays the disputing team after a withdrawal.


def test_a_withdrawn_opener_still_names_the_disputing_team(
    event: Event, member: User, players: list[Player]
) -> None:
    match = _record(event, member, players)
    run_digests()
    mail.outbox.clear()
    _committed(dispute_match, match, actor=players[0].account)
    _committed(dispute_match, match, actor=players[2].account)
    _committed(withdraw_dispute, match, actor=players[0].account)

    result = run_digests()

    assert players[3].account.email in _told()
    assert players[2].account.email in _told()
    assert result.dropped_stale == 0


# Item 2: a confirmation request stops once the recipient's team confirmed.


@pytest.fixture
def trial_event() -> Event:
    made: Event = EventFactory.create(organizer=verified_organizer(trial=True))
    return made


def test_a_confirmed_team_gets_no_confirmation_request(
    trial_event: Event, players: list[Player]
) -> None:
    submitter = UserFactory.create()
    OrganizerMemberFactory.create(organizer=trial_event.organizer, account=submitter)
    match = _record(trial_event, submitter, players)
    _committed(confirm_match, match, actor=players[0].account)

    result = run_digests()

    assert players[0].account.email not in _told()
    assert players[1].account.email not in _told()
    assert {players[2].account.email, players[3].account.email} <= _told()
    assert result.dropped_stale == 2


def test_a_match_no_longer_pending_gets_no_confirmation_request(
    trial_event: Event, players: list[Player]
) -> None:
    submitter = UserFactory.create()
    OrganizerMemberFactory.create(organizer=trial_event.organizer, account=submitter)
    match = _record(trial_event, submitter, players)
    _committed(confirm_match, match, actor=players[0].account)
    _committed(confirm_match, match, actor=players[2].account)

    result = run_digests()

    subjects = {str(m.subject) for m in mail.outbox}
    assert REQUESTS not in subjects
    assert REQUEST not in subjects
    assert not NoticeDigestEntry.objects.filter(
        kind=NoticeKind.MATCH_CONFIRMATION_REQUESTED
    ).exists()
    assert result.dropped_stale >= 4


# Item 3: a hold notice stops once the recipient's side vouched.


def _two_holds(players: list[Player]) -> tuple[Match, Match]:
    first = _self_reported(players, WORKFLOW_GAMES)
    _committed(confirm_match, first, actor=players[0].account)
    _committed(confirm_match, first, actor=players[2].account)
    run_digests()
    mail.outbox.clear()
    second = _self_reported(players, ((2, 11), (3, 11)))
    return first, second


def test_a_side_that_vouched_gets_no_hold_notice(players: list[Player]) -> None:
    first, second = _two_holds(players)
    for match in (first, second):
        _committed(vouch_for_match, match, actor=players[0].account)

    result = run_digests()

    assert players[0].account.email not in _told()
    assert players[1].account.email not in _told()
    assert {players[2].account.email, players[3].account.email} <= _told()
    assert result.dropped_stale == 4


def test_a_settled_hold_sends_no_hold_notice(players: list[Player]) -> None:
    first, second = _two_holds(players)
    for match in (first, second):
        _committed(vouch_for_match, match, actor=players[0].account)
        _committed(vouch_for_match, match, actor=players[2].account)

    result = run_digests()

    assert not NoticeDigestEntry.objects.filter(kind=NoticeKind.MATCH_HELD).exists()
    assert all("MATCHES ON HOLD" not in str(m.body) for m in mail.outbox)
    assert result.dropped_stale >= 8


# Item 7: a notice stored again during a run stays for the next run.


def test_an_entry_stored_again_during_the_send_stays(
    event: Event,
    member: User,
    players: list[Player],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    match = _record(event, member, players)
    render = digest._render
    stored: list[bool] = []

    def render_then_store(account: Any, entries: Any) -> Any:
        built = render(account, entries)
        if not stored:
            stored.append(True)
            notices.send_recorded_notice(match.pk)
        return built

    monkeypatch.setattr(digest, "_render", render_then_store)
    first = run_digests()
    monkeypatch.undo()

    assert first.sent == 4
    # Stored again after the first Account's email was built from the row
    # it read: that row changed, so it waits for the next run. The other
    # Accounts read their rows after the change and sent them.
    assert NoticeDigestEntry.objects.count() == 1
    assert run_digests().sent == 1
    assert not NoticeDigestEntry.objects.exists()


def test_a_stale_entry_stored_again_during_the_check_stays(
    event: Event,
    member: User,
    players: list[Player],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    match = _record(event, member, players)
    void_for_test(match)
    still_true = digest._still_true

    def check_then_store(entry: NoticeDigestEntry, account: Any) -> bool:
        result = still_true(entry, account)
        notices._store(
            notices._one(entry.kind, account, entry.match, entry.team or None)
        )
        return result

    monkeypatch.setattr(digest, "_still_true", check_then_store)
    result = run_digests()

    assert result.dropped_stale == 0
    assert NoticeDigestEntry.objects.count() == 4


# Item 8: entries are locked in row id order.


def test_entries_are_locked_in_row_id_order(
    event: Event, member: User, players: list[Player]
) -> None:
    match = _record(event, member, players)
    with CaptureQueriesContext(connection) as stored:
        notices.send_recorded_notice(match.pk)
    with CaptureQueriesContext(connection) as sent:
        run_digests()

    locks = [
        q["sql"]
        for q in [*stored.captured_queries, *sent.captured_queries]
        if "FOR UPDATE" in q["sql"] and "matches_noticedigestentry" in q["sql"]
    ]
    assert locks
    for sql in locks:
        assert 'ORDER BY "matches_noticedigestentry"."id" ASC' in sql


# Item 9: one bad entry holds back only itself.


def test_one_bad_entry_holds_back_only_itself(
    event: Event,
    member: User,
    players: list[Player],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    me = players[0]
    good = _record(event, member, players)
    bad = _record(
        event,
        member,
        [me, PlayerFactory.create(), PlayerFactory.create(), PlayerFactory.create()],
        ((11, 5), (11, 6)),
    )
    render = digest._render

    def refuse_bad(account: Any, entries: list[NoticeDigestEntry]) -> Any:
        if any(entry.match_id == bad.pk for entry in entries):
            raise ValueError("made-up refusal")
        return render(account, entries)

    monkeypatch.setattr(digest, "_render", refuse_bad)
    with caplog.at_level(logging.WARNING, logger=digest.__name__):
        result = run_digests()

    [mine] = [m for m in mail.outbox if m.to == [me.account.email]]
    assert str(good.public_code) in str(mine.body)
    assert str(bad.public_code) not in str(mine.body)
    kept = NoticeDigestEntry.objects.filter(match=bad)
    assert kept.count() == 4
    assert result.failed == 4
    [entry] = kept.filter(account=me.account)
    assert (
        f"Could not build the notice digest for account {me.account_id}, "
        f"entry {entry.pk} (ValueError)."
    ) in caplog.messages


def test_a_database_error_on_one_account_does_not_stop_the_run(
    event: Event,
    member: User,
    players: list[Player],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    match = _record(event, member, players)
    void_for_test(match)
    drop = digest._drop
    calls: list[int] = []

    def failing_once(entries: Any) -> int:
        calls.append(1)
        if len(calls) == 1:
            raise OperationalError("made-up")
        return drop(entries)

    monkeypatch.setattr(digest, "_drop", failing_once)
    with caplog.at_level(logging.WARNING, logger=digest.__name__):
        result = run_digests()

    assert result.dropped_stale == 3
    assert NoticeDigestEntry.objects.count() == 1
    assert any(
        m.startswith("Could not send the notice digest for account ")
        and m.endswith("(OperationalError).")
        for m in caplog.messages
    )
    assert "made-up" not in caplog.text


# Item 6: a soft time limit after the queue committed keeps the count.


def test_the_soft_limit_after_the_commit_keeps_the_send_counted(
    event: Event,
    member: User,
    players: list[Player],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _record(event, member, players)
    queue = digest._queue

    def queue_then_stop(*args: Any, **kwargs: Any) -> Any:
        queue(*args, **kwargs)
        raise SoftTimeLimitExceeded

    monkeypatch.setattr(digest, "_queue", queue_then_stop)
    with pytest.raises(SoftTimeLimitExceeded):
        run_digests()

    assert _used() == 1
    assert NoticeDigestEntry.objects.count() == 3


# Item 11: a cache error is not a budget deferral.


def test_a_cache_error_is_logged_apart_from_a_deferral(
    event: Event,
    member: User,
    players: list[Player],
    caplog: pytest.LogCaptureFixture,
) -> None:
    _record(event, member, players)

    with (
        pytest.MonkeyPatch.context() as patch,
        caplog.at_level(logging.WARNING),
    ):
        patch.setattr(cache, "incr", _raise_connection_error)
        result = run_digests()

    assert result.sent == 0
    assert result.deferred == 4
    assert NoticeDigestEntry.objects.count() == 4
    assert not any(m.startswith("Email digests deferred") for m in caplog.messages)
    assert "Could not reserve a digest send (ConnectionError)." in caplog.messages
    assert cache.get(budget._flag_key("deferred", DAY)) is None


def _raise_connection_error(*args: Any, **kwargs: Any) -> int:
    raise RedisConnectionError("made-up")
