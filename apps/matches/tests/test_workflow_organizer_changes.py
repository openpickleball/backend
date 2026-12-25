"""The Organizer's correction and void of its Event's matches (#566).

``edit_match`` and ``void_match`` with ``as_organizer=True`` take a
required reason for a pending, confirmed, or disputed match, and apply
``permissions.manages_event_matches`` before anything is read and again
under the locks. A member may change a match they play in, except one
with a dispute, open or settled (#596). The other paths are unchanged. Made-up data only.
"""

from collections.abc import Callable
from datetime import date
from typing import Any

import pytest
from django.contrib.contenttypes.models import ContentType

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs.models import Organizer, OrganizerMember
from apps.clubs.services import unverify_organizer
from apps.clubs.tests.factories import (
    OrganizerMemberFactory,
    end_trial_for_test,
    verified_organizer,
    verify,
)
from apps.events.models import Event
from apps.events.tests.factories import EventFactory
from apps.matches import workflow
from apps.matches.models import Match, MatchFormat, MatchStatus
from apps.matches.permissions import MatchActionDenied
from apps.matches.services import record_match
from apps.matches.tests.factories import raw_update, void_for_test
from apps.matches.workflow import (
    MatchStateError,
    ReasonRequired,
    dispute_match,
    edit_match,
    void_match,
)
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

PLAYED_ON = date(2026, 6, 1)
REASON = "Made-up reason for a test."


@pytest.fixture
def event() -> Event:
    made: Event = EventFactory.create(organizer=verified_organizer())
    return made


@pytest.fixture
def players() -> list[Player]:
    return [PlayerFactory.create() for _ in range(2)]


def _member(event: Event, account: User | None = None) -> User:
    member: User = account or UserFactory.create()
    OrganizerMemberFactory.create(organizer=event.organizer, account=member)
    return member


def _record(event: Event, players: list[Player]) -> Match:
    return record_match(
        format=MatchFormat.SINGLES,
        team_a=players[:1],
        team_b=players[1:],
        games=((11, 7),),
        played_on=PLAYED_ON,
        submitted_by_user=_member(event),
        event=event,
    ).match


def _in_status(event: Event, players: list[Player], status: str) -> Match:
    match = _record(event, players)
    if status == MatchStatus.DISPUTED:
        return dispute_match(match, actor=players[0].account)
    if status == MatchStatus.PENDING:
        # No service leaves an Event match pending outside a trial.
        raw_update(match, status=MatchStatus.PENDING)
        return Match.objects.get(pk=match.pk)
    return match


def _edit(match: Match, actor: Any, players: list[Player], **overrides: Any) -> Match:
    kwargs: dict[str, Any] = {
        "actor": actor,
        "reason": REASON,
        "format": MatchFormat.SINGLES,
        "team_a": players[:1],
        "team_b": players[1:],
        "games": ((11, 3),),
        "played_on": PLAYED_ON,
        "as_organizer": True,
    }
    kwargs.update(overrides)
    return edit_match(match, **kwargs)


def _status(match: Match) -> str:
    return Match.objects.get(pk=match.pk).status


def _events(match: Match, action: str) -> list[AuditEvent]:
    return list(
        AuditEvent.objects.filter(
            action=action,
            target_content_type=ContentType.objects.get_for_model(Match),
            target_object_id=str(match.pk),
        ).order_by("pk")
    )


def _during(
    monkeypatch: pytest.MonkeyPatch, name: str, change: Callable[[], None]
) -> None:
    """Run ``change`` as the service takes the match's row lock."""
    original = getattr(workflow, name)

    def locking(match: Match) -> Match:
        change()
        return original(match)  # type: ignore[no-any-return]

    monkeypatch.setattr(workflow, name, locking)


def _unverify(organizer: Organizer) -> Callable[[], None]:
    def change() -> None:
        verifier = organizer.verified_by
        assert verifier is not None
        unverify_organizer(organizer, actor=verifier)

    return change


def _restart_trial(organizer: Organizer) -> Callable[[], None]:
    def change() -> None:
        _unverify(organizer)()
        verify(Organizer.objects.get(pk=organizer.pk), trial=True)

    return change


# Correction.


@pytest.mark.parametrize(
    ("status", "correction_status"),
    [
        (MatchStatus.PENDING, MatchStatus.PENDING),
        (MatchStatus.CONFIRMED, MatchStatus.CONFIRMED),
        (MatchStatus.DISPUTED, MatchStatus.CONFIRMED),
    ],
)
def test_a_member_corrects_a_match_in_any_open_status(
    event: Event, players: list[Player], status: str, correction_status: str
) -> None:
    match = _in_status(event, players, status)
    member = _member(event)

    corrected = _edit(match, member, players)

    assert _status(match) == MatchStatus.VOIDED
    assert corrected.status == correction_status
    assert corrected.corrects_id == match.pk
    [edit] = _events(match, AuditAction.MATCH_EDIT)
    assert edit.reason == REASON
    assert edit.actor_user_id == member.pk


@pytest.mark.parametrize(
    "status", [MatchStatus.PENDING, MatchStatus.CONFIRMED, MatchStatus.DISPUTED]
)
def test_a_correction_needs_a_reason(
    event: Event, players: list[Player], status: str
) -> None:
    match = _in_status(event, players, status)
    written = AuditEvent.objects.count()

    with pytest.raises(ReasonRequired):
        _edit(match, _member(event), players, reason="  ")

    assert _status(match) == status
    assert AuditEvent.objects.count() == written


def test_a_voided_match_is_refused_before_the_reason(
    event: Event, players: list[Player]
) -> None:
    match = void_for_test(_record(event, players))

    with pytest.raises(MatchStateError):
        _edit(match, _member(event), players, reason="")


def test_as_organizer_and_as_player_together_is_an_error(
    event: Event, players: list[Player]
) -> None:
    match = _record(event, players)

    with pytest.raises(ValueError, match="organizer"):
        _edit(match, _member(event), players, as_player=True)


@pytest.mark.parametrize(
    ("status", "correction_status"),
    [
        (MatchStatus.PENDING, MatchStatus.PENDING),
        (MatchStatus.CONFIRMED, MatchStatus.CONFIRMED),
    ],
)
def test_a_member_who_plays_corrects_a_pending_or_confirmed_match(
    event: Event, players: list[Player], status: str, correction_status: str
) -> None:
    match = _in_status(event, players, status)
    playing = _member(event, players[0].account)

    corrected = _edit(match, playing, players)

    assert _status(match) == MatchStatus.VOIDED
    assert corrected.status == correction_status
    assert corrected.corrects_id == match.pk
    [edit] = _events(match, AuditAction.MATCH_EDIT)
    assert edit.reason == REASON
    assert edit.actor_user_id == playing.pk


def test_a_member_may_add_their_own_player_in_a_correction(
    event: Event, players: list[Player]
) -> None:
    match = _record(event, players)
    newcomer = PlayerFactory.create()
    member = _member(event, newcomer.account)

    corrected = _edit(match, member, players, team_b=[newcomer])

    assert _status(match) == MatchStatus.VOIDED
    assert corrected.status == MatchStatus.CONFIRMED
    assert corrected.participants.filter(player=newcomer).exists()


def test_a_member_who_plays_may_not_correct_a_disputed_match(
    event: Event, players: list[Player]
) -> None:
    match = _in_status(event, players, MatchStatus.DISPUTED)
    written = AuditEvent.objects.count()

    with pytest.raises(MatchActionDenied):
        _edit(match, _member(event, players[1].account), players)

    assert _status(match) == MatchStatus.DISPUTED
    assert AuditEvent.objects.count() == written
    assert not Match.objects.filter(corrects=match).exists()


def test_a_disputed_correction_adding_the_member_is_refused(
    event: Event, players: list[Player]
) -> None:
    match = _in_status(event, players, MatchStatus.DISPUTED)
    newcomer = PlayerFactory.create()
    written = AuditEvent.objects.count()

    with pytest.raises(MatchActionDenied):
        _edit(match, _member(event, newcomer.account), players, team_b=[newcomer])

    assert _status(match) == MatchStatus.DISPUTED
    assert AuditEvent.objects.count() == written


def test_a_dispute_before_the_row_lock_refuses_a_playing_member_s_correction(
    event: Event, players: list[Player], monkeypatch: pytest.MonkeyPatch
) -> None:
    match = _record(event, players)
    playing = _member(event, players[0].account)
    _during(
        monkeypatch,
        "_lock_row",
        lambda: raw_update(match, status=MatchStatus.DISPUTED),
    )

    with pytest.raises(MatchActionDenied):
        _edit(match, playing, players)

    assert _status(match) != MatchStatus.VOIDED
    assert not Match.objects.filter(corrects=match).exists()
    assert _events(match, AuditAction.MATCH_EDIT) == []


def test_a_trial_match_is_refused(players: list[Player]) -> None:
    organizer = verified_organizer(trial=True)
    trial_event: Event = EventFactory.create(organizer=organizer)
    match = _record(trial_event, players)
    end_trial_for_test(organizer)

    with pytest.raises(MatchActionDenied):
        _edit(match, _member(trial_event), players)


def test_an_unverify_before_the_row_lock_refuses_the_correction(
    event: Event, players: list[Player], monkeypatch: pytest.MonkeyPatch
) -> None:
    match = _record(event, players)
    member = _member(event)
    _during(monkeypatch, "_lock_row", _unverify(event.organizer))

    with pytest.raises(MatchActionDenied):
        _edit(match, member, players)


def test_a_trial_started_before_the_row_lock_refuses_the_correction(
    event: Event, players: list[Player], monkeypatch: pytest.MonkeyPatch
) -> None:
    match = _record(event, players)
    member = _member(event)
    _during(monkeypatch, "_lock_row", _restart_trial(event.organizer))

    with pytest.raises(MatchActionDenied):
        _edit(match, member, players)


def test_a_membership_removed_before_the_row_lock_refuses_the_correction(
    event: Event, players: list[Player], monkeypatch: pytest.MonkeyPatch
) -> None:
    match = _record(event, players)
    member = _member(event)

    def remove() -> None:
        OrganizerMember.objects.filter(account=member).delete()

    _during(monkeypatch, "_lock_row", remove)

    with pytest.raises(MatchActionDenied):
        _edit(match, member, players)


def test_without_as_organizer_a_reason_on_a_confirmed_match_is_still_refused(
    event: Event, players: list[Player]
) -> None:
    match = _record(event, players)

    with pytest.raises(workflow.ReasonRefused):
        _edit(match, _member(event), players, as_organizer=False)


# Void.


@pytest.mark.parametrize("status", [MatchStatus.PENDING, MatchStatus.CONFIRMED])
def test_a_member_voids_a_match_with_a_reason(
    event: Event, players: list[Player], status: str
) -> None:
    match = _in_status(event, players, status)
    member = _member(event)

    void_match(match, actor=member, reason=REASON, as_organizer=True)

    assert _status(match) == MatchStatus.VOIDED
    [voided] = _events(match, AuditAction.MATCH_VOID)
    assert voided.reason == REASON
    assert voided.actor_user_id == member.pk


def test_a_member_voids_a_disputed_match_as_a_dispute_outcome(
    event: Event, players: list[Player]
) -> None:
    match = _in_status(event, players, MatchStatus.DISPUTED)
    member = _member(event)

    void_match(match, actor=member, reason=REASON, as_organizer=True)

    assert _status(match) == MatchStatus.VOIDED
    [outcome] = _events(match, AuditAction.DISPUTE_OUTCOME)
    assert outcome.reason == REASON
    assert outcome.actor_user_id == member.pk
    assert _events(match, AuditAction.MATCH_VOID) == []


@pytest.mark.parametrize(
    "status", [MatchStatus.PENDING, MatchStatus.CONFIRMED, MatchStatus.DISPUTED]
)
def test_a_void_needs_a_reason(
    event: Event, players: list[Player], status: str
) -> None:
    match = _in_status(event, players, status)

    with pytest.raises(ReasonRequired):
        void_match(match, actor=_member(event), reason=" ", as_organizer=True)

    assert _status(match) == status


def test_a_voided_match_gets_a_state_error_before_the_reason(
    event: Event, players: list[Player]
) -> None:
    match = void_for_test(_record(event, players))

    with pytest.raises(MatchStateError):
        void_match(match, actor=_member(event), reason="", as_organizer=True)


@pytest.mark.parametrize("status", [MatchStatus.PENDING, MatchStatus.CONFIRMED])
def test_a_member_who_plays_voids_a_pending_or_confirmed_match(
    event: Event, players: list[Player], status: str
) -> None:
    match = _in_status(event, players, status)
    playing = _member(event, players[1].account)

    void_match(match, actor=playing, reason=REASON, as_organizer=True)

    assert _status(match) == MatchStatus.VOIDED
    [voided] = _events(match, AuditAction.MATCH_VOID)
    assert voided.reason == REASON
    assert voided.actor_user_id == playing.pk


def test_a_member_who_plays_may_not_void_a_disputed_match(
    event: Event, players: list[Player]
) -> None:
    match = _in_status(event, players, MatchStatus.DISPUTED)

    with pytest.raises(MatchActionDenied):
        void_match(
            match,
            actor=_member(event, players[1].account),
            reason=REASON,
            as_organizer=True,
        )

    assert _status(match) == MatchStatus.DISPUTED
    assert _events(match, AuditAction.DISPUTE_OUTCOME) == []
    assert _events(match, AuditAction.MATCH_VOID) == []


def test_a_dispute_before_the_lock_refuses_a_playing_member_s_void(
    event: Event, players: list[Player], monkeypatch: pytest.MonkeyPatch
) -> None:
    match = _record(event, players)
    playing = _member(event, players[1].account)
    _during(
        monkeypatch,
        "_lock",
        lambda: raw_update(match, status=MatchStatus.DISPUTED),
    )

    with pytest.raises(MatchActionDenied):
        void_match(match, actor=playing, reason=REASON, as_organizer=True)

    assert _status(match) != MatchStatus.VOIDED
    assert _events(match, AuditAction.MATCH_VOID) == []


@pytest.mark.parametrize("status", [MatchStatus.CONFIRMED, MatchStatus.DISPUTED])
def test_an_unverify_before_the_lock_refuses_the_void(
    event: Event,
    players: list[Player],
    monkeypatch: pytest.MonkeyPatch,
    status: str,
) -> None:
    match = _in_status(event, players, status)
    member = _member(event)
    _during(monkeypatch, "_lock", _unverify(event.organizer))

    with pytest.raises(MatchActionDenied):
        void_match(match, actor=member, reason=REASON, as_organizer=True)

    assert _status(match) == status


@pytest.mark.parametrize("status", [MatchStatus.CONFIRMED, MatchStatus.DISPUTED])
def test_a_trial_started_before_the_lock_refuses_the_void(
    event: Event,
    players: list[Player],
    monkeypatch: pytest.MonkeyPatch,
    status: str,
) -> None:
    match = _in_status(event, players, status)
    member = _member(event)
    _during(monkeypatch, "_lock", _restart_trial(event.organizer))

    with pytest.raises(MatchActionDenied):
        void_match(match, actor=member, reason=REASON, as_organizer=True)

    assert _status(match) == status


def test_without_as_organizer_a_void_still_refuses_a_reason(
    event: Event, players: list[Player]
) -> None:
    match = _record(event, players)

    with pytest.raises(workflow.ReasonRefused):
        void_match(match, actor=_member(event), reason=REASON)
