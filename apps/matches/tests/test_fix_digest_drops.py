"""The notice digest never drops an email silently (#37, ADR 0127).

Only a stale notice (the match state or the permission rule no longer
holds) or an inactive Account's notices are dropped, and each run counts
and logs them by category, with counts only. Anything that could still
be sent (a render error, an unexpected error) stays stored for the next
run. A dispute notice goes only to the team that did not open the
current dispute, as ``send_dispute_notices`` sends it. Made-up data only.
"""

import logging
from typing import Any

import pytest
from django.core import mail
from django.test import TestCase

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.clubs.tests.factories import OrganizerMemberFactory
from apps.events.models import Event
from apps.matches import digest, tasks
from apps.matches.models import Match, MatchFormat, NoticeDigestEntry, NoticeKind
from apps.matches.services import record_match
from apps.matches.tests.conftest import WORKFLOW_GAMES, WORKFLOW_PLAYED_ON
from apps.matches.tests.digest import run_digests
from apps.matches.tests.factories import void_for_test
from apps.matches.workflow import dispute_match, withdraw_dispute
from apps.players.models import Player

pytestmark = [pytest.mark.django_db, pytest.mark.digest_waits]

DROPPED = "Notice digest dropped {stale} stale entries and {inactive} entries of inactive accounts."


@pytest.fixture
def member(event: Event) -> User:
    account: User = UserFactory.create()
    OrganizerMemberFactory.create(organizer=event.organizer, account=account)
    return account


def _record(event: Event, member: User, players: list[Player]) -> Match:
    with TestCase.captureOnCommitCallbacks(execute=True):
        return record_match(
            format=MatchFormat.DOUBLES,
            team_a=players[:2],
            team_b=players[2:],
            games=WORKFLOW_GAMES,
            played_on=WORKFLOW_PLAYED_ON,
            submitted_by_user=member,
            event=event,
        ).match


def _digest_logs(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.name == digest.__name__]


def test_stale_entries_are_counted_and_logged(
    event: Event,
    member: User,
    players: list[Player],
    caplog: pytest.LogCaptureFixture,
) -> None:
    match = _record(event, member, players)
    void_for_test(match)

    with caplog.at_level(logging.INFO, logger=digest.__name__):
        result = run_digests()

    assert (result.dropped_stale, result.dropped_inactive, result.failed) == (4, 0, 0)
    assert not NoticeDigestEntry.objects.exists()
    [line] = _digest_logs(caplog)
    assert line.levelno >= logging.INFO
    assert line.getMessage() == DROPPED.format(stale=4, inactive=0)


def test_inactive_accounts_are_counted_and_logged(
    event: Event,
    member: User,
    players: list[Player],
    caplog: pytest.LogCaptureFixture,
) -> None:
    _record(event, member, players)
    account = players[3].account
    account.is_active = False
    account.save(update_fields=["is_active"])

    with caplog.at_level(logging.INFO, logger=digest.__name__):
        result = run_digests()

    assert (result.sent, result.dropped_stale, result.dropped_inactive) == (3, 0, 1)
    assert not NoticeDigestEntry.objects.exists()
    [line] = _digest_logs(caplog)
    assert line.getMessage() == DROPPED.format(stale=0, inactive=1)
    assert account.email not in line.getMessage()


def test_a_render_error_keeps_the_entries(
    event: Event,
    member: User,
    players: list[Player],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _record(event, member, players)

    def refuse(*args: Any, **kwargs: Any) -> Any:
        raise ValueError("made-up refusal")

    monkeypatch.setattr(digest, "_render", refuse)
    with caplog.at_level(logging.INFO, logger=digest.__name__):
        result = run_digests()

    assert mail.outbox == []
    assert (result.sent, result.dropped, result.failed) == (0, 0, 4)
    assert NoticeDigestEntry.objects.count() == 4
    messages = [r.getMessage() for r in _digest_logs(caplog)]
    assert len(messages) == 4
    for message in messages:
        assert message.startswith("Could not build the notice digest for account ")
        assert message.endswith("(ValueError).")
    assert "made-up refusal" not in caplog.text

    monkeypatch.undo()
    assert run_digests().sent == 4
    assert not NoticeDigestEntry.objects.exists()


def test_an_unexpected_error_keeps_the_entries_and_the_run_goes_on(
    event: Event,
    member: User,
    players: list[Player],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _record(event, member, players)
    broken = players[0].account_id
    still_true = digest._still_true

    def check(entry: NoticeDigestEntry, account: Any) -> bool:
        if entry.account_id == broken:
            raise RuntimeError("made-up failure")
        return still_true(entry, account)

    monkeypatch.setattr(digest, "_still_true", check)
    result = run_digests()

    assert (result.sent, result.dropped, result.failed) == (3, 0, 1)
    assert list(NoticeDigestEntry.objects.values_list("account_id", flat=True)) == [
        broken
    ]


def test_the_task_returns_every_count(
    event: Event, member: User, players: list[Player]
) -> None:
    _record(event, member, players)

    assert tasks.send_notice_digests() == {
        "sent": 4,
        "deferred": 0,
        "dropped": 0,
        "dropped_stale": 0,
        "dropped_inactive": 0,
        "failed": 0,
        "busy": False,
    }


def test_the_disputing_team_gets_no_notice_of_its_own_dispute(
    event: Event, member: User, players: list[Player]
) -> None:
    match = _record(event, member, players)
    run_digests()
    mail.outbox.clear()
    with TestCase.captureOnCommitCallbacks(execute=True):
        dispute_match(match, actor=players[0].account)
    with TestCase.captureOnCommitCallbacks(execute=True):
        withdraw_dispute(match, actor=players[0].account)
    # Team B now opens the dispute: team B's entries from team A's
    # dispute no longer hold, and team A's new ones do.
    with TestCase.captureOnCommitCallbacks(execute=True):
        dispute_match(match, actor=players[2].account)

    run_digests()

    told = {message.to[0] for message in mail.outbox}
    assert {players[0].account.email, players[1].account.email} <= told
    assert players[2].account.email not in told
    assert players[3].account.email not in told
    assert not NoticeDigestEntry.objects.filter(kind=NoticeKind.MATCH_DISPUTED).exists()
