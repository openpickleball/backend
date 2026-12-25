"""Voiding one match as part of an Organizer's upload void (#761).

``void_match(as_organizer=True, upload=True)`` follows every rule of the
Organizer's single void, with one exception: during the Organizer's
trial, and for a trial match, a pending match may be voided. A confirmed
or disputed one is refused, also when it became so before the row lock.
It queues no notice of its own. Without ``upload`` nothing changes.
Made-up data only.
"""

from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pytest

from apps.accounts.models import User
from apps.audit.models import AuditAction
from apps.clubs.tests.factories import end_trial_for_test, verified_organizer
from apps.events.models import Event
from apps.events.tests.factories import EventFactory
from apps.matches import workflow
from apps.matches.models import Match, MatchStatus
from apps.matches.permissions import (
    MatchActionDenied,
    OrganizerChangeRefusal,
    manages_event_matches,
    organizer_change_refusal,
)
from apps.matches.tests.clock import PINNED_TODAY, pin_today
from apps.matches.tests.void_dispute_builders import (
    REASON,
    event_match,
    events_of,
    member_of,
)
from apps.matches.workflow import (
    confirm_match,
    dispute_match,
    resolve_dispute,
    void_match,
)
from apps.players.models import Player

pytestmark = pytest.mark.django_db

Capture = Callable[..., Any]


@pytest.fixture
def trial_event() -> Event:
    made: Event = EventFactory.create(organizer=verified_organizer(trial=True))
    return made


def _confirm(match: Match, players: list[Player]) -> Match:
    confirm_match(match, actor=players[0].account)
    return confirm_match(match, actor=players[2].account)


def _trial_match(
    event: Event, players: list[Player], member: User, status: str
) -> Match:
    match = event_match(event, players, member)
    assert match.organizer_trial
    if status != MatchStatus.PENDING:
        match = _confirm(match, players)
    if status == MatchStatus.DISPUTED:
        match = dispute_match(match, actor=players[0].account)
    assert match.status == status
    return match


def _status(match: Match) -> str:
    return Match.objects.get(pk=match.pk).status


# The rule


@pytest.mark.parametrize("ended", [False, True])
def test_only_the_flag_lets_a_pending_trial_match_through(
    trial_event: Event, players: list[Player], ended: bool
) -> None:
    member = member_of(trial_event)
    match = _trial_match(trial_event, players, member, MatchStatus.PENDING)
    if ended:
        end_trial_for_test(trial_event.organizer)

    assert (
        organizer_change_refusal(member, match=match, pending_in_trial=True)
    ) is None
    assert manages_event_matches(member, match=match, pending_in_trial=True)
    assert organizer_change_refusal(member, match=match) == OrganizerChangeRefusal.TRIAL


@pytest.mark.parametrize("status", [MatchStatus.CONFIRMED, MatchStatus.DISPUTED])
def test_the_flag_lets_no_other_trial_match_through(
    trial_event: Event, players: list[Player], status: str
) -> None:
    member = member_of(trial_event)
    match = _trial_match(trial_event, players, member, status)

    assert (
        organizer_change_refusal(member, match=match, pending_in_trial=True)
        == OrganizerChangeRefusal.TRIAL
    )


def test_the_flag_changes_nothing_without_a_match(trial_event: Event) -> None:
    member = member_of(trial_event)

    assert (
        organizer_change_refusal(member, event_id=trial_event.pk, pending_in_trial=True)
        == OrganizerChangeRefusal.TRIAL
    )


def test_the_change_window_still_applies_to_a_pending_trial_match(
    players: list[Player], monkeypatch: pytest.MonkeyPatch
) -> None:
    event: Event = EventFactory.create(
        organizer=verified_organizer(trial=True),
        end_date=PINNED_TODAY - timedelta(days=31),
    )
    member = member_of(event)
    match = _trial_match(event, players, member, MatchStatus.PENDING)
    pin_today(monkeypatch)

    assert (
        organizer_change_refusal(member, match=match, pending_in_trial=True)
        == OrganizerChangeRefusal.WINDOW_CLOSED
    )


# The void


def test_an_upload_void_voids_a_pending_trial_match(
    trial_event: Event, players: list[Player]
) -> None:
    member = member_of(trial_event)
    match = _trial_match(trial_event, players, member, MatchStatus.PENDING)

    void_match(match, actor=member, reason=REASON, as_organizer=True, upload=True)

    assert _status(match) == MatchStatus.VOIDED
    [event] = events_of(match, AuditAction.MATCH_VOID)
    assert event.after == {"status": "voided", "rule": "organizer_void"}
    assert event.reason == REASON


def test_a_single_void_still_refuses_a_pending_trial_match(
    trial_event: Event, players: list[Player]
) -> None:
    member = member_of(trial_event)
    match = _trial_match(trial_event, players, member, MatchStatus.PENDING)

    with pytest.raises(MatchActionDenied):
        void_match(match, actor=member, reason=REASON, as_organizer=True)

    assert _status(match) == MatchStatus.PENDING


@pytest.mark.parametrize("ended", [False, True])
@pytest.mark.parametrize("status", [MatchStatus.CONFIRMED, MatchStatus.DISPUTED])
def test_an_upload_void_refuses_a_confirmed_or_disputed_trial_match(
    trial_event: Event, players: list[Player], status: str, ended: bool
) -> None:
    member = member_of(trial_event)
    match = _trial_match(trial_event, players, member, status)
    if ended:
        end_trial_for_test(trial_event.organizer)

    with pytest.raises(MatchActionDenied):
        void_match(match, actor=member, reason=REASON, as_organizer=True, upload=True)

    assert _status(match) == status
    assert events_of(match, AuditAction.MATCH_VOID) == []


def test_a_trial_match_confirmed_before_the_lock_is_refused(
    trial_event: Event, players: list[Player], monkeypatch: pytest.MonkeyPatch
) -> None:
    member = member_of(trial_event)
    match = _trial_match(trial_event, players, member, MatchStatus.PENDING)
    share_lock_event = getattr(workflow, "share_lock_event")  # noqa: B009 - not a public name of workflow

    def confirmed_meanwhile(event_id: int) -> None:
        monkeypatch.setattr(workflow, "share_lock_event", share_lock_event)
        _confirm(match, players)
        share_lock_event(event_id)

    monkeypatch.setattr(workflow, "share_lock_event", confirmed_meanwhile)

    with pytest.raises(MatchActionDenied):
        void_match(match, actor=member, reason=REASON, as_organizer=True, upload=True)

    assert events_of(match, AuditAction.MATCH_VOID) == []


@pytest.mark.parametrize("disputed", [False, True])
def test_an_upload_void_queues_no_notice(
    event: Event,
    players: list[Player],
    disputed: bool,
    django_capture_on_commit_callbacks: Capture,
) -> None:
    member = member_of(event)
    match = event_match(event, players, member)
    if disputed:
        match = dispute_match(match, actor=players[0].account)

    with django_capture_on_commit_callbacks() as callbacks:
        void_match(match, actor=member, reason=REASON, as_organizer=True, upload=True)

    assert _status(match) == MatchStatus.VOIDED
    names = [getattr(getattr(c, "func", c), "__name__", "") for c in callbacks]
    assert "send_void_notice" not in names
    action = AuditAction.DISPUTE_OUTCOME if disputed else AuditAction.MATCH_VOID
    assert len(events_of(match, action)) == 1


def test_a_settled_dispute_still_queues_its_notice(
    event: Event,
    players: list[Player],
    django_capture_on_commit_callbacks: Capture,
) -> None:
    member = member_of(event)
    match = event_match(event, players, member)
    match = dispute_match(match, actor=players[0].account)

    with django_capture_on_commit_callbacks() as callbacks:
        resolve_dispute(match, actor=member, outcome="voided", reason=REASON)

    names = [getattr(getattr(c, "func", c), "__name__", "") for c in callbacks]
    assert "send_void_notice" in names


def test_only_an_organizer_voids_an_upload(event: Event, players: list[Player]) -> None:
    member = member_of(event)
    match = event_match(event, players, member)

    with pytest.raises(ValueError, match="as its Organizer"):
        void_match(match, actor=member, upload=True)

    assert _status(match) == MatchStatus.CONFIRMED
