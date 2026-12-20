"""What a player report's own changes do to the trusted match beside it
(#712, ADR 0148): its confirmation, a dispute, and the hold period.
Made-up data only.

A report holds a trusted match only while it is confirmed and has other
scores, so each change of its status may change what counts.
"""

from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pytest
from django.conf import settings
from django.core import mail
from django.utils import timezone

from apps.accounts.models import User
from apps.audit.models import AuditAction, AuditEvent
from apps.events.models import Event
from apps.matches.models import Match, MatchFlag, MatchFormat, MatchStatus
from apps.matches.services import record_match
from apps.matches.signals import MatchChange
from apps.matches.tests.conftest import WORKFLOW_PLAYED_ON, SignalLog
from apps.matches.tests.factories import raw_update
from apps.matches.tests.repeat_builders import (
    S1,
    S2,
    Games,
    an_event,
    confirm_report,
    direct_sender,
    event_sender,
    four_players,
    member_of,
    report,
)
from apps.matches.workflow import (
    dispute_match,
    expire_disputes_and_holds,
    expire_unconfirmed_matches,
    withdraw_dispute,
)
from apps.players.models import Player

pytestmark = pytest.mark.django_db

Capture = Callable[..., Any]
HOLD = timedelta(days=settings.MATCH_DUPLICATE_HOLD_DAYS)


@pytest.fixture
def players() -> list[Player]:
    return four_players()


@pytest.fixture
def event() -> Event:
    return an_event()


def _trusted(event: Event, players: list[Player], games: Games = S1) -> Match:
    return event_sender(event).send(players, games)


def _status(match: Match) -> str:
    return Match.objects.get(pk=match.pk).status


def _counted() -> set[Match]:
    return set(Match.objects.counted())


# Signals and what counts


def test_confirming_a_report_holds_the_trusted_match(
    event: Event, players: list[Player], signals: SignalLog
) -> None:
    trusted = _trusted(event, players)
    reported = report(players, S2)
    assert signals.changes(trusted) == []
    assert _counted() == {trusted}

    confirm_report(reported, players)

    assert _counted() == set()
    assert signals.changes(trusted) == [MatchChange.HOLD]


def test_confirming_the_same_scores_changes_nothing(
    event: Event, players: list[Player], signals: SignalLog
) -> None:
    reported = report(players, S1)
    trusted = _trusted(event, players)

    confirm_report(reported, players)

    assert _counted() == {trusted}
    assert signals.changes(trusted) == []


def test_a_dispute_of_the_report_lets_the_trusted_match_go(
    event: Event, players: list[Player], signals: SignalLog
) -> None:
    trusted = _trusted(event, players)
    reported = confirm_report(report(players, S2), players)
    signals.changed.clear()

    dispute_match(reported, actor=players[2].account)
    assert _counted() == {trusted}
    assert signals.changes(trusted) == [MatchChange.RELEASE]

    withdraw_dispute(reported, actor=players[2].account)
    assert _counted() == set()
    assert signals.changes(trusted) == [MatchChange.RELEASE, MatchChange.HOLD]


def test_a_withdrawal_back_to_pending_holds_nothing(
    event: Event, players: list[Player], signals: SignalLog
) -> None:
    trusted = _trusted(event, players)
    reported = report(players, S2)
    dispute_match(reported, actor=players[2].account)

    withdraw_dispute(reported, actor=players[2].account)

    assert _status(reported) == MatchStatus.PENDING
    assert _counted() == {trusted}
    assert signals.changes(trusted) == []


def test_a_member_confirming_a_report_holds_another_senders_match(
    event: Event, players: list[Player], signals: SignalLog
) -> None:
    """The member's one match has no number, so it confirms the report."""
    trusted = direct_sender().send(players, S2)
    reported = report(players, S1)
    member: User = member_of(event)

    recorded = record_match(
        format=MatchFormat.DOUBLES,
        team_a=players[:2],
        team_b=players[2:],
        games=S1,
        played_on=WORKFLOW_PLAYED_ON,
        submitted_by_user=member,
        event=event,
    )

    assert (recorded.match, recorded.created) == (reported, False)
    assert _counted() == set()
    assert signals.changes(trusted) == [MatchChange.HOLD]


# Notices


def _told(match: Match) -> set[str]:
    return {
        message.to[0]
        for message in mail.outbox
        if str(match.public_code) in str(message.body)
    }


def test_the_hold_notice_goes_out_when_the_report_is_confirmed(
    event: Event, players: list[Player], django_capture_on_commit_callbacks: Capture
) -> None:
    with django_capture_on_commit_callbacks(execute=True):
        trusted = direct_sender().send(players, S1)
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        reported = report(players, S2)
    assert _told(trusted) == set()

    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        confirm_report(reported, players)

    assert _told(trusted) == {player.account.email for player in players}


def test_no_hold_notice_for_the_same_scores(
    players: list[Player], django_capture_on_commit_callbacks: Capture
) -> None:
    reported = report(players, S1)
    trusted = direct_sender().send(players, S1)
    mail.outbox.clear()

    with django_capture_on_commit_callbacks(execute=True):
        confirm_report(reported, players)

    assert _told(trusted) == set()


# The hold period


def _flags_began(ago: timedelta) -> None:
    MatchFlag.objects.update(created_at=timezone.now() - ago)


def _expire_in(days: float) -> int:
    return expire_disputes_and_holds(now=timezone.now() + timedelta(days=days))


def _expired_by(match: Match) -> dict[str, Any]:
    event = AuditEvent.objects.get(
        action=AuditAction.MATCH_EXPIRE, target_object_id=str(match.pk)
    )
    return event.after or {}


@pytest.mark.parametrize("confirmed", [True, False], ids=["confirmed", "pending"])
def test_the_hold_period_voids_a_report_with_the_same_scores(
    event: Event, players: list[Player], confirmed: bool, signals: SignalLog
) -> None:
    """The report came first, and the trusted match still stands."""
    reported = report(players, S1)
    trusted = _trusted(event, players)
    if confirmed:
        confirm_report(reported, players)
    _flags_began(HOLD + timedelta(hours=1))

    assert expire_disputes_and_holds() == 1

    assert _status(reported) == MatchStatus.VOIDED
    assert _expired_by(reported) == {"status": "voided", "rule": "duplicate_hold"}
    assert _counted() == {trusted}
    assert signals.changes(trusted) == []


def test_a_report_is_not_voided_for_a_disputed_trusted_match(
    event: Event, players: list[Player]
) -> None:
    reported = report(players, S1)
    trusted = _trusted(event, players)
    confirm_report(reported, players)
    raw_update(trusted, status=MatchStatus.DISPUTED)
    _flags_began(HOLD + timedelta(hours=1))

    assert expire_disputes_and_holds() == 0

    assert _status(reported) == MatchStatus.CONFIRMED


def test_the_period_starts_when_the_earlier_report_is_confirmed(
    event: Event, players: list[Player]
) -> None:
    """The trusted match was never held before, so nobody could vouch."""
    reported = report(players, S2)
    trusted = _trusted(event, players)
    _flags_began(HOLD + timedelta(days=5))
    confirm_report(reported, players)

    assert expire_disputes_and_holds() == 0
    assert _expire_in(HOLD.days - 1) == 0
    assert _expire_in(HOLD.days + 1) == 1

    assert _status(trusted) == MatchStatus.VOIDED
    assert _counted() == {reported}


def test_a_withdrawn_dispute_starts_the_period_again(
    event: Event, players: list[Player]
) -> None:
    reported = report(players, S2)
    trusted = _trusted(event, players)
    _flags_began(HOLD + timedelta(days=5))
    confirm_report(reported, players)
    confirms = AuditEvent.objects.filter(
        action=AuditAction.MATCH_CONFIRM, target_object_id=str(reported.pk)
    )
    assert confirms.count() == 1
    dispute_match(reported, actor=players[2].account)
    withdraw_dispute(reported, actor=players[2].account)

    assert _expire_in(HOLD.days + 1) == 1
    latest = (
        AuditEvent.objects.filter(
            action=AuditAction.MATCH_DISPUTE_WITHDRAW,
            target_object_id=str(reported.pk),
        )
        .values_list("created_at", flat=True)
        .get()
    )
    assert latest > confirms.get().created_at
    assert _status(trusted) == MatchStatus.VOIDED


def test_a_report_with_no_known_confirmation_voids_no_trusted_match(
    event: Event, players: list[Player]
) -> None:
    reported = report(players, S2)
    trusted = _trusted(event, players)
    raw_update(reported, status=MatchStatus.CONFIRMED)
    _flags_began(HOLD + timedelta(days=5))

    assert _expire_in(60) == 0

    assert _status(trusted) == MatchStatus.CONFIRMED


def test_a_later_report_is_the_newer_match(event: Event, players: list[Player]) -> None:
    """Its period starts at its confirmation too: its players are told then."""
    trusted = _trusted(event, players)
    reported = confirm_report(report(players, S2), players)
    _flags_began(HOLD + timedelta(hours=1))

    assert expire_disputes_and_holds() == 0
    assert _expire_in(HOLD.days + 1) == 1

    assert _status(reported) == MatchStatus.VOIDED
    assert _counted() == {trusted}


def test_a_report_nobody_confirms_expires_beside_a_trusted_match(
    event: Event, players: list[Player]
) -> None:
    reported = report(players, S2)
    trusted = _trusted(event, players)

    expire_unconfirmed_matches(now=timezone.now() + timedelta(days=365))

    assert _status(reported) == MatchStatus.VOIDED
    assert _counted() == {trusted}


def test_the_hold_notice_names_the_day_the_period_ends(
    event: Event, players: list[Player], django_capture_on_commit_callbacks: Capture
) -> None:
    reported = report(players, S2)
    trusted = direct_sender().send(players, S1)
    _flags_began(HOLD - timedelta(days=1))
    mail.outbox.clear()

    with django_capture_on_commit_callbacks(execute=True):
        confirm_report(reported, players)

    ends_on = (timezone.now() + HOLD).date()
    [body, *_] = [
        str(message.body)
        for message in mail.outbox
        if str(trusted.public_code) in str(message.body)
    ]
    assert str(ends_on.day) in body
    assert str(ends_on.year) in body
