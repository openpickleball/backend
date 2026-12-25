"""Delta review fixes for the notice digest (#37, ADR 0127).

Every entry the digest deletes is counted, also when an Account's send
stops at the budget; dropping takes the Account's lock before the entry
rows, as Account deletion does; ``failed`` counts Accounts; and an
Account's matches are listed in the order their entries were stored,
whatever the clock said. Made-up data only.
"""

from datetime import date, timedelta
from typing import Any
from unittest import mock

import pytest
from django.core import mail
from django.test import TestCase
from django.utils import timezone

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.clubs.tests.factories import OrganizerMemberFactory
from apps.emails import budget
from apps.events.models import Event
from apps.matches import digest
from apps.matches.models import Match, MatchFormat, NoticeDigestEntry
from apps.matches.services import record_match
from apps.matches.tests.conftest import WORKFLOW_PLAYED_ON
from apps.matches.tests.digest import run_digests
from apps.matches.tests.factories import void_for_test
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory

pytestmark = [pytest.mark.django_db, pytest.mark.digest_waits]

DAY = date(2026, 12, 10)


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
    member: User,
    players: list[Player],
    games: tuple[tuple[int, int], ...],
) -> Match:
    with TestCase.captureOnCommitCallbacks(execute=True):
        return record_match(
            format=MatchFormat.DOUBLES,
            team_a=players[:2],
            team_b=players[2:],
            games=games,
            played_on=WORKFLOW_PLAYED_ON,
            submitted_by_user=member,
            event=event,
        ).match


def test_every_deleted_entry_is_counted_when_the_budget_stops_the_run(
    event: Event, member: User
) -> None:
    me = PlayerFactory.create()
    voided = _record(
        event,
        member,
        [me, *[PlayerFactory.create() for _ in range(3)]],
        ((11, 3), (11, 4)),
    )
    _record(
        event,
        member,
        [me, *[PlayerFactory.create() for _ in range(3)]],
        ((11, 5), (11, 6)),
    )
    void_for_test(voided)
    before = NoticeDigestEntry.objects.count()

    with mock.patch.object(
        budget, "reserve_digest_send", side_effect=budget.BudgetUnavailable
    ):
        result = run_digests()

    deleted = before - NoticeDigestEntry.objects.count()
    assert result.dropped == deleted
    assert result.dropped_stale == deleted


def test_dropping_takes_the_account_lock_before_the_entries(
    event: Event,
    member: User,
    players: list[Player],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    match = _record(event, member, players, ((11, 3), (11, 4)))
    void_for_test(match)
    order: list[str] = []
    hold = digest.hold_active_account
    lock = digest._lock

    def note_hold(account_id: int) -> bool:
        order.append("account")
        return hold(account_id)

    def note_lock(pks: list[int]) -> Any:
        order.append("entries")
        return lock(pks)

    monkeypatch.setattr(digest, "hold_active_account", note_hold)
    monkeypatch.setattr(digest, "_lock", note_lock)
    result = run_digests()

    assert result.dropped_stale == 4
    assert order == ["account", "entries"] * 4


def test_failed_counts_accounts(
    event: Event,
    member: User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    me = PlayerFactory.create()
    for games in (((11, 3), (11, 4)), ((11, 5), (11, 6))):
        _record(event, member, [me, *[PlayerFactory.create() for _ in range(3)]], games)

    def refuse(*args: Any, **kwargs: Any) -> Any:
        raise ValueError("made-up refusal")

    monkeypatch.setattr(digest, "_render", refuse)
    result = run_digests()

    # Seven Accounts, one of them with two entries.
    assert NoticeDigestEntry.objects.count() == 8
    assert result.failed == 7


def test_matches_are_listed_in_the_order_they_were_stored(
    event: Event, member: User
) -> None:
    me = PlayerFactory.create()
    matches = [
        _record(
            event,
            member,
            [me, *[PlayerFactory.create() for _ in range(3)]],
            ((11, score), (11, score + 1)),
        )
        for score in (1, 3, 5)
    ]
    # A clock step back: the later entries carry earlier times.
    now = timezone.now()
    for index, match in enumerate(matches):
        NoticeDigestEntry.objects.filter(match=match).update(
            created_at=now - timedelta(minutes=index)
        )

    run_digests()

    [mine] = [m for m in mail.outbox if m.to == [me.account.email]]
    positions = [str(mine.body).index(str(m.public_code)) for m in matches]
    assert positions == sorted(positions)
