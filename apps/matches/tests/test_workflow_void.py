"""Voiding one match through ``workflow.void_match`` (#33).

The partner DELETE calls it. A match that is not disputed is voided by an
actor ``can_void_match`` allows, with no reason, under the lineup and row
locks, with one ``match.void`` Audit Event. A disputed match goes through
``resolve_dispute`` (outcome voided, ``settles_dispute``, a required
reason). Made-up data only.
"""

from datetime import date
from typing import Any

import pytest
from django.contrib.contenttypes.models import ContentType

from apps.audit.models import AuditAction, AuditEvent
from apps.clubs.tests.factories import verified_organizer
from apps.events.models import Event
from apps.events.tests.factories import EventFactory
from apps.matches import workflow
from apps.matches.models import FlagReason, Match, MatchFlag, MatchFormat, MatchStatus
from apps.matches.permissions import MatchActionDenied, MatchPermissionDenied
from apps.matches.services import record_match
from apps.matches.signals import MatchChange
from apps.matches.tests.conftest import SignalLog
from apps.matches.tests.factories import raw_update
from apps.matches.workflow import (
    MatchStateError,
    ReasonRefused,
    ReasonRequired,
    dispute_match,
    resolve_dispute,
    void_match,
)
from apps.partners.models import PartnerApplication
from apps.partners.tests.factories import (
    OrganizerApplicationGrantFactory,
    approved_application,
)
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

PLAYED_ON = date(2026, 6, 1)
REASON = "Made-up reason for a test."


def _granted(event: Event) -> PartnerApplication:
    application = approved_application()
    OrganizerApplicationGrantFactory.create(
        organizer=event.organizer, application=application
    )
    return application


@pytest.fixture
def event() -> Event:
    made: Event = EventFactory.create(organizer=verified_organizer())
    return made


@pytest.fixture
def trial_event() -> Event:
    made: Event = EventFactory.create(organizer=verified_organizer(trial=True))
    return made


@pytest.fixture
def application(event: Event) -> PartnerApplication:
    return _granted(event)


@pytest.fixture
def players() -> list[Player]:
    return [PlayerFactory.create() for _ in range(2)]


def _record(
    event: Event,
    players: list[Player],
    application: PartnerApplication,
    games: tuple[tuple[int, int], ...] = ((11, 7),),
) -> Match:
    return record_match(
        format=MatchFormat.SINGLES,
        team_a=players[:1],
        team_b=players[1:],
        games=games,
        played_on=PLAYED_ON,
        submitted_by_application=application,
        event=event,
    ).match


def _audits(match: Match, action: AuditAction | None = None) -> list[AuditEvent]:
    events = AuditEvent.objects.filter(
        target_content_type=ContentType.objects.get_for_model(Match),
        target_object_id=str(match.pk),
    )
    if action is not None:
        events = events.filter(action=action)
    return list(events)


def _status(match: Match) -> str:
    return Match.objects.get(pk=match.pk).status


def test_voiding_a_confirmed_match_audits_it_and_sends_match_changed_once(
    event: Event,
    application: PartnerApplication,
    players: list[Player],
    signals: SignalLog,
) -> None:
    match = _record(event, players, application)
    assert match.status == MatchStatus.CONFIRMED
    signals.changed.clear()

    voided = void_match(match, actor=application)

    assert voided.status == MatchStatus.VOIDED
    assert _status(match) == MatchStatus.VOIDED
    assert signals.changes(match) == [MatchChange.VOID]
    [audit] = _audits(match, AuditAction.MATCH_VOID)
    assert audit.actor_application == application
    assert audit.before == {"status": MatchStatus.CONFIRMED}
    assert audit.after == {"status": MatchStatus.VOIDED}
    assert audit.reason == ""


def test_voiding_a_pending_match_sends_no_signal(
    trial_event: Event, players: list[Player], signals: SignalLog
) -> None:
    application = _granted(trial_event)
    match = _record(trial_event, players, application)
    assert match.status == MatchStatus.PENDING
    signals.changed.clear()

    void_match(match, actor=application)

    assert _status(match) == MatchStatus.VOIDED
    assert signals.changed == []
    [audit] = _audits(match, AuditAction.MATCH_VOID)
    assert audit.before == {"status": MatchStatus.PENDING}


def test_a_voided_match_gets_match_state_error(
    event: Event, application: PartnerApplication, players: list[Player]
) -> None:
    match = _record(event, players, application)
    void_match(match, actor=application)

    with pytest.raises(MatchStateError):
        void_match(match, actor=application)

    assert len(_audits(match, AuditAction.MATCH_VOID)) == 1


def test_a_reason_on_a_match_that_is_not_disputed_is_refused(
    event: Event, application: PartnerApplication, players: list[Player]
) -> None:
    match = _record(event, players, application)
    before = len(_audits(match))

    with pytest.raises(ReasonRefused):
        void_match(match, actor=application, reason=REASON)

    assert _status(match) == MatchStatus.CONFIRMED
    assert len(_audits(match)) == before


def test_a_disputed_match_is_settled_as_voided_with_the_reason(
    event: Event, application: PartnerApplication, players: list[Player]
) -> None:
    match = _record(event, players, application)
    dispute_match(match, actor=players[0].account)

    void_match(match, actor=application, reason=REASON)

    assert _status(match) == MatchStatus.VOIDED
    [audit] = _audits(match, AuditAction.DISPUTE_OUTCOME)
    assert audit.reason == REASON
    assert audit.actor_application == application
    assert audit.after == {"status": MatchStatus.VOIDED}
    assert _audits(match, AuditAction.MATCH_VOID) == []


@pytest.mark.parametrize("reason", ["", "   "])
def test_a_disputed_match_needs_a_reason(
    event: Event, application: PartnerApplication, players: list[Player], reason: str
) -> None:
    match = _record(event, players, application)
    dispute_match(match, actor=players[0].account)
    before = len(_audits(match))

    with pytest.raises(ReasonRequired):
        void_match(match, actor=application, reason=reason)

    assert _status(match) == MatchStatus.DISPUTED
    assert len(_audits(match)) == before


def test_reason_required_is_a_value_error_with_fixed_text() -> None:
    assert issubclass(ReasonRequired, ValueError)
    assert str(ReasonRequired()) == "Give a reason for the dispute outcome."


def test_resolve_dispute_raises_reason_required(
    event: Event, application: PartnerApplication, players: list[Player]
) -> None:
    match = _record(event, players, application)
    dispute_match(match, actor=players[0].account)

    with pytest.raises(ReasonRequired):
        resolve_dispute(
            match, actor=application, outcome=MatchStatus.VOIDED, reason=" "
        )


def test_a_disputed_match_of_an_organizer_in_its_trial_is_a_state_error(
    trial_event: Event, players: list[Player]
) -> None:
    application = _granted(trial_event)
    match = _record(trial_event, players, application)
    dispute_match(match, actor=players[0].account)
    before = len(_audits(match))

    with pytest.raises(MatchStateError):
        void_match(match, actor=application, reason=REASON)

    assert _status(match) == MatchStatus.DISPUTED
    assert len(_audits(match)) == before


def _other_application(event: Event) -> PartnerApplication:
    return _granted(event)


@pytest.mark.parametrize("disputed", [False, True])
def test_a_refused_actor_gets_match_action_denied_and_nothing_is_written(
    event: Event,
    application: PartnerApplication,
    players: list[Player],
    disputed: bool,
) -> None:
    match = _record(event, players, application)
    if disputed:
        dispute_match(match, actor=players[0].account)
    status = _status(match)
    before = len(_audits(match))
    kwargs: dict[str, Any] = {"reason": REASON} if disputed else {}

    with pytest.raises(MatchActionDenied):
        void_match(match, actor=_other_application(event), **kwargs)

    assert _status(match) == status
    assert len(_audits(match)) == before


def test_an_unsaved_match_is_refused(application: PartnerApplication) -> None:
    with pytest.raises(MatchActionDenied):
        void_match(Match(), actor=application)


def test_voiding_a_held_match_releases_the_other_side(
    event: Event,
    application: PartnerApplication,
    players: list[Player],
    signals: SignalLog,
) -> None:
    earlier = _record(event, players, application)
    newer = _record(event, players, application, games=((11, 5),))
    assert MatchFlag.objects.filter(
        match=newer, duplicate_of=earlier, reason=FlagReason.POSSIBLE_DUPLICATE
    ).exists()
    assert not Match.objects.counted().filter(pk=earlier.pk).exists()
    signals.changed.clear()

    void_match(newer, actor=application)

    assert Match.objects.counted().filter(pk=earlier.pk).exists()
    assert signals.changes(earlier) == [MatchChange.RELEASE]


# The checks under the locks (criterion 10)


def _nothing_written(match: Match, status: str, events: int) -> None:
    assert _status(match) == status
    assert AuditEvent.objects.count() == events


def test_an_organizer_unverified_under_the_lock_refuses_the_void(
    event: Event,
    application: PartnerApplication,
    players: list[Player],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    match = _record(event, players, application)
    events = AuditEvent.objects.count()

    def unverified(event_id: int | None) -> bool:
        raise MatchPermissionDenied

    monkeypatch.setattr(workflow, "hold_organizer_trial", unverified)

    with pytest.raises(MatchActionDenied):
        void_match(match, actor=application)

    _nothing_written(match, MatchStatus.CONFIRMED, events)


def test_the_rule_failing_under_the_lock_refuses_the_void(
    event: Event,
    application: PartnerApplication,
    players: list[Player],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    match = _record(event, players, application)
    events = AuditEvent.objects.count()
    answers = iter([True, False])
    monkeypatch.setattr(workflow, "can_void_match", lambda actor, match: next(answers))

    with pytest.raises(MatchActionDenied):
        void_match(match, actor=application)

    _nothing_written(match, MatchStatus.CONFIRMED, events)


def test_a_match_disputed_before_the_lock_is_a_state_error(
    event: Event,
    application: PartnerApplication,
    players: list[Player],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    match = _record(event, players, application)
    events = AuditEvent.objects.count()
    original = workflow._lock

    def disputed_first(locking: Match) -> Match:
        raw_update(locking, status=MatchStatus.DISPUTED)
        return original(locking)

    monkeypatch.setattr(workflow, "_lock", disputed_first)

    with pytest.raises(MatchStateError):
        void_match(match, actor=application)

    # The raw update rolled back with the refused void.
    _nothing_written(match, MatchStatus.CONFIRMED, events)
