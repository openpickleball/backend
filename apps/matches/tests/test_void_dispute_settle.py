"""Settling a player's dispute of an Organizer's void: upheld, restored, or
corrected (#586, ADR 0131). Made-up data only."""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from apps.accounts.models import User
from apps.audit.models import AuditAction
from apps.clubs.models import ClubOrganizerGrant, OrganizerMember
from apps.clubs.tests.factories import ClubFactory, ClubOrganizerGrantFactory
from apps.events.models import Event
from apps.matches import workflow
from apps.matches.models import (
    BestOf,
    FlagReason,
    GameTarget,
    Match,
    MatchConfirmation,
    MatchFlag,
    MatchFormat,
    MatchStatus,
    ScoringType,
    SubmissionBatch,
    VoidDispute,
    WinBy,
)
from apps.matches.permissions import (
    MatchActionDenied,
    MatchPermissionDenied,
    OrganizerChangeRefusal,
    organizer_change_refusal,
)
from apps.matches.services import (
    DuplicateKind,
    DuplicateMatchError,
    MatchValidationError,
    hold_submitting_account,
    record_match,
)
from apps.matches.tests.conftest import WORKFLOW_PLAYED_ON, SignalLog
from apps.matches.tests.factories import raw_update
from apps.matches.tests.void_dispute_builders import (
    REASON,
    back_to_trial,
    event_match,
    events_of,
    member_of,
    organizer_void,
    unverify,
)
from apps.matches.workflow import (
    MatchStateError,
    ReasonRequired,
    correct_voided_match,
    dispute_match,
    dispute_void,
    edit_match,
    expire_disputes_and_holds,
    resolve_dispute,
    restore_voided_match,
    uphold_void,
    void_match,
    withdraw_void_dispute,
)
from apps.partners.tests.factories import approved_application
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

SETTLE_REASON = "Made-up reason for settling it."
OTHER_GAMES = ((11, 3), (11, 5))


@pytest.fixture
def member(event: Event) -> User:
    return member_of(event)


@pytest.fixture
def disputed(event: Event, players: list[Player], member: User) -> Match:
    match = organizer_void(event_match(event, players, member), member)
    return dispute_void(match, actor=players[0].account)


def _correct(match: Match, actor: Any, players: list[Player], **changes: Any) -> Match:
    fields: dict[str, Any] = {
        "format": MatchFormat.DOUBLES,
        "team_a": players[:2],
        "team_b": players[2:],
        "games": OTHER_GAMES,
        "played_on": WORKFLOW_PLAYED_ON,
        "reason": SETTLE_REASON,
    }
    fields.update(changes)
    return correct_voided_match(match, actor=actor, **fields)


def _settle(how: str, match: Match, actor: Any, reason: str = SETTLE_REASON) -> Match:
    if how == "upheld":
        return uphold_void(match, actor=actor, reason=reason)
    if how == "restored":
        return restore_voided_match(match, actor=actor, reason=reason)
    players = [row.player for row in match.participants.order_by("team", "pk")]
    return _correct(match, actor, players, reason=reason)


HOWS = ["upheld", "restored", "corrected"]


def _outcomes(match: Match) -> list[str]:
    return list(
        VoidDispute.objects.filter(match=match)
        .order_by("pk")
        .values_list("outcome", flat=True)
    )


def _nothing_settled(match: Match) -> None:
    assert _outcomes(match) == [""]
    assert not Match.objects.filter(corrects=match).exists()
    assert events_of(match, AuditAction.MATCH_VOID_DISPUTE_OUTCOME) == []


# Upheld.


def test_upheld_closes_every_open_dispute_and_the_void_stands(
    disputed: Match, players: list[Player], member: User, signals: SignalLog
) -> None:
    dispute_void(disputed, actor=players[1].account)
    dispute_void(disputed, actor=players[2].account)
    withdraw_void_dispute(disputed, actor=players[1].account)
    before = Match.objects.filter(pk=disputed.pk).values().get()

    returned = uphold_void(disputed, actor=member, reason=SETTLE_REASON)

    assert returned.pk == disputed.pk
    assert _outcomes(disputed) == ["upheld", "withdrawn", "upheld"]
    assert Match.objects.filter(pk=disputed.pk).values().get() == before
    assert not Match.objects.filter(corrects=disputed).exists()
    [event] = events_of(disputed, AuditAction.MATCH_VOID_DISPUTE_OUTCOME)
    assert event.actor_user == member
    assert (event.before, event.after, event.reason) == (
        {"void_dispute": "open"},
        {"void_dispute": "upheld"},
        SETTLE_REASON,
    )
    assert events_of(disputed, AuditAction.DISPUTE_OUTCOME) == []
    assert (signals.confirmed, signals.changed) == ([], [])


# Restored.


def test_restored_makes_one_confirmed_copy(
    disputed: Match, players: list[Player], member: User, signals: SignalLog
) -> None:
    before = Match.objects.filter(pk=disputed.pk).values().get()

    restored = restore_voided_match(disputed, actor=member, reason=SETTLE_REASON)

    assert Match.objects.filter(pk=disputed.pk).values().get() == before
    stored = Match.objects.get(pk=restored.pk)
    assert stored.status == MatchStatus.CONFIRMED
    assert stored.is_counted()
    assert stored.corrects_id == disputed.pk
    assert stored.submitted_by_user == member
    assert _outcomes(disputed) == ["restored"]
    [event] = events_of(disputed, AuditAction.MATCH_VOID_DISPUTE_OUTCOME)
    assert (event.before, event.after, event.reason) == (
        {"void_dispute": "open"},
        {"void_dispute": "restored", "corrected_by": stored.public_code},
        SETTLE_REASON,
    )
    # One event for the settlement: no edit or confirm beside it.
    assert events_of(disputed, AuditAction.MATCH_EDIT) == []
    assert events_of(stored) == []
    assert signals.confirmed == [stored.pk]
    assert signals.changed == []


def test_the_copy_holds_every_field_of_the_voided_match(
    event: Event, players: list[Player]
) -> None:
    club = ClubFactory.create()
    ClubOrganizerGrantFactory.create(organizer=event.organizer, club=club)
    member = member_of(event)
    submitter = member_of(event)
    batch = SubmissionBatch.objects.create(
        submitted_by_user=submitter, event=event, club=club
    )
    match = event_match(
        event,
        players,
        submitter,
        club=club,
        submission_batch=batch,
        games=((15, 13), (12, 15), (16, 15)),
        best_of=BestOf.THREE,
        game_target=GameTarget.FIFTEEN,
        scoring_type=ScoringType.RALLY,
        win_by=WinBy.ONE,
        score_cap=21,
        played_at=datetime(2026, 6, 1, 16, 30, tzinfo=UTC),
        played_at_utc_offset=-240,
        location="Made-up Courts",
        event_label="Made-up open doubles",
        bracket_label="Made-up final",
        sequence=7,
    )
    organizer_void(match, member)
    dispute_void(match, actor=players[3].account)

    restored = restore_voided_match(match, actor=member, reason=SETTLE_REASON)

    changed = {
        "id",
        "public_code",
        "created_at",
        "status",
        "corrects_id",
        "submitted_by_user_id",
        "submission_batch_id",
    }
    old: dict[str, Any] = dict(Match.objects.filter(pk=match.pk).values().get())
    new: dict[str, Any] = dict(Match.objects.filter(pk=restored.pk).values().get())
    assert {key for key in old if old[key] != new[key]} == changed
    assert new["submission_batch_id"] is None
    assert new["submitted_by_user_id"] == member.pk
    assert _teams(restored) == _teams(match)
    assert _games(restored) == _games(match)


def _teams(match: Match) -> list[tuple[int, str]]:
    return list(match.participants.order_by("pk").values_list("player_id", "team"))


def _games(match: Match) -> list[tuple[int, int, int]]:
    return list(
        match.games.order_by("game_number").values_list(
            "game_number", "team_a_score", "team_b_score"
        )
    )


def test_the_copy_keeps_its_type_and_rating_format(
    event: Event, disputed: Match, players: list[Player], member: User
) -> None:
    # The Event's kind and a player's division changed since.
    old = Match.objects.get(pk=disputed.pk)
    other_kind = "league" if event.kind != "league" else "tournament"
    Event.objects.filter(pk=event.pk).update(kind=other_kind)
    Player.objects.filter(pk=players[0].pk).update(gender_division="")

    restored = restore_voided_match(disputed, actor=member, reason=SETTLE_REASON)

    assert (restored.match_type, restored.rating_format) == (
        old.match_type,
        old.rating_format,
    )


def test_an_application_s_match_is_restored_without_its_external_id(
    event: Event, players: list[Player], member: User
) -> None:
    application = approved_application(organizer=event.organizer)
    match = event_match(
        event,
        players,
        None,  # type: ignore[arg-type]
        submitted_by_application=application,
        external_id="made-up-1",
    )
    organizer_void(match, member)
    dispute_void(match, actor=players[0].account)

    restored = restore_voided_match(match, actor=member, reason=SETTLE_REASON)

    assert restored.external_id == ""
    assert restored.submitted_by_application is None
    assert restored.submitted_by_user == member
    assert Match.objects.get(pk=match.pk).external_id == "made-up-1"


def test_old_confirmations_are_not_copied(
    event: Event, players: list[Player], member: User
) -> None:
    match = event_match(event, players, member)
    dispute_match(match, actor=players[0].account)
    workflow.withdraw_dispute(match, actor=players[0].account)
    organizer_void(match, member)
    dispute_void(match, actor=players[0].account)

    restored = restore_voided_match(match, actor=member, reason=SETTLE_REASON)

    assert MatchConfirmation.objects.filter(match=match).count() == 2
    assert not MatchConfirmation.objects.filter(match=restored).exists()


def test_a_match_pending_at_the_void_is_restored_confirmed(
    event: Event, players: list[Player], member: User
) -> None:
    match = event_match(event, players, member)
    raw_update(match, status=MatchStatus.PENDING)
    organizer_void(match, member)
    dispute_void(match, actor=players[0].account)

    restored = restore_voided_match(match, actor=member, reason=SETTLE_REASON)

    assert restored.status == MatchStatus.CONFIRMED


def test_a_deleted_player_of_the_match_stays_in_the_copy(
    disputed: Match, players: list[Player], member: User
) -> None:
    User.objects.filter(pk=players[3].account.pk).update(is_active=False)

    restored = restore_voided_match(disputed, actor=member, reason=SETTLE_REASON)

    assert _teams(restored) == _teams(disputed)


# Corrected.


def test_corrected_makes_one_confirmed_match_from_the_body(
    disputed: Match, players: list[Player], member: User, signals: SignalLog
) -> None:
    newcomer = PlayerFactory.create()
    teams = [players[0], players[1], players[2], newcomer]

    corrected = _correct(disputed, member, teams, location="Made-up Courts")

    assert corrected.status == MatchStatus.CONFIRMED
    assert corrected.corrects_id == disputed.pk
    assert corrected.submitted_by_user == member
    assert corrected.event_id == disputed.event_id
    assert corrected.match_type == disputed.match_type
    assert corrected.location == "Made-up Courts"
    assert _games(corrected) == [(1, 11, 3), (2, 11, 5)]
    assert {pk for pk, _ in _teams(corrected)} == {player.pk for player in teams}
    assert _outcomes(disputed) == ["corrected"]
    [event] = events_of(disputed, AuditAction.MATCH_VOID_DISPUTE_OUTCOME)
    assert event.after == {
        "void_dispute": "corrected",
        "corrected_by": corrected.public_code,
    }
    assert event.reason == SETTLE_REASON
    assert signals.confirmed == [corrected.pk]
    assert signals.changed == []


def test_a_correction_adds_no_deleted_player(
    disputed: Match, players: list[Player], member: User
) -> None:
    gone = PlayerFactory.create()
    User.objects.filter(pk=gone.account.pk).update(is_active=False)

    with pytest.raises(MatchValidationError):
        _correct(disputed, member, [*players[:3], gone])

    _nothing_settled(disputed)


def test_a_correction_s_issues_write_nothing(
    disputed: Match, players: list[Player], member: User
) -> None:
    with pytest.raises(MatchValidationError):
        _correct(disputed, member, players, games=((11, 10),))

    _nothing_settled(disputed)


# Who settles, and when.


@pytest.mark.parametrize("how", HOWS)
def test_another_member_settles_long_after_the_change_window(
    event: Event, disputed: Match, how: str
) -> None:
    Event.objects.filter(pk=event.pk).update(end_date=WORKFLOW_PLAYED_ON)
    other = member_of(event)
    # The Event ended long ago, so no member changes its matches any more.
    assert (
        organizer_change_refusal(other, match=disputed)
        == OrganizerChangeRefusal.WINDOW_CLOSED
    )

    _settle(how, disputed, other)

    assert _outcomes(disputed) == [how]


def _not_a_member(event: Event, players: list[Player], member: User) -> User:
    return PlayerFactory.create().account


def _plays(event: Event, players: list[Player], member: User) -> User:
    return member_of(event, players[2].account)


def _no_mfa(event: Event, players: list[Player], member: User) -> User:
    return member_of(event, mfa=False)


def _held(event: Event, players: list[Player], member: User) -> User:
    return member_of(event, hold_ends_at=datetime(2999, 1, 1, tzinfo=UTC))


def _unverified(event: Event, players: list[Player], member: User) -> User:
    unverify(event.organizer)
    return member


def _in_trial(event: Event, players: list[Player], member: User) -> User:
    back_to_trial(event.organizer)
    return member


def _trial_match(event: Event, players: list[Player], member: User) -> User:
    for match in Match.objects.filter(event=event):
        raw_update(match, organizer_trial=True)
    return member


@pytest.mark.parametrize("how", HOWS)
@pytest.mark.parametrize(
    "refused",
    [_not_a_member, _plays, _no_mfa, _held, _unverified, _in_trial, _trial_match],
)
def test_anyone_else_is_refused_and_nothing_is_written(
    event: Event,
    disputed: Match,
    players: list[Player],
    member: User,
    how: str,
    refused: Callable[[Event, list[Player], User], User],
) -> None:
    actor = refused(event, players, member)

    with pytest.raises(MatchActionDenied):
        _settle(how, disputed, actor)

    _nothing_settled(disputed)


@pytest.mark.parametrize("how", HOWS)
def test_the_submitting_application_is_refused(
    event: Event, players: list[Player], member: User, how: str
) -> None:
    application = approved_application(organizer=event.organizer)
    match = event_match(
        event,
        players,
        None,  # type: ignore[arg-type]
        submitted_by_application=application,
    )
    organizer_void(match, member)
    dispute_void(match, actor=players[0].account)

    with pytest.raises(MatchActionDenied):
        _settle(how, match, application)

    _nothing_settled(match)


@pytest.mark.parametrize("how", HOWS)
def test_a_moderator_is_refused(disputed: Match, moderator: User, how: str) -> None:
    with pytest.raises(MatchActionDenied):
        _settle(how, disputed, moderator)

    _nothing_settled(disputed)


def test_a_member_who_would_play_in_the_correction_is_refused(
    event: Event, disputed: Match, players: list[Player]
) -> None:
    newcomer = PlayerFactory.create()
    actor = member_of(event, newcomer.account)

    with pytest.raises(MatchActionDenied):
        _correct(disputed, actor, [*players[:3], newcomer])

    _nothing_settled(disputed)


@pytest.mark.parametrize("how", ["restored", "corrected"])
def test_a_new_match_needs_the_club_s_consent(
    event: Event, players: list[Player], member: User, how: str
) -> None:
    club = ClubFactory.create()
    grant = ClubOrganizerGrantFactory.create(organizer=event.organizer, club=club)
    match = event_match(event, players, member, club=club)
    organizer_void(match, member)
    dispute_void(match, actor=players[0].account)
    ClubOrganizerGrant.objects.filter(pk=grant.pk).delete()

    with pytest.raises(MatchActionDenied):
        _settle(how, match, member)
    _nothing_settled(match)

    # Upholding files nothing new under the Club's name.
    uphold_void(match, actor=member, reason=SETTLE_REASON)
    assert _outcomes(match) == ["upheld"]


@pytest.mark.parametrize("how", HOWS)
@pytest.mark.parametrize("change", ["unverified", "removed"])
def test_authority_lost_before_the_locks_refuses_it(
    event: Event,
    disputed: Match,
    member: User,
    monkeypatch: pytest.MonkeyPatch,
    how: str,
    change: str,
) -> None:
    original = hold_submitting_account

    def losing(account: object) -> None:
        original(account)
        if change == "unverified":
            unverify(event.organizer)
        else:
            OrganizerMember.objects.filter(account=member).delete()

    monkeypatch.setattr(workflow, "hold_submitting_account", losing)

    with pytest.raises(MatchActionDenied):
        _settle(how, disputed, member)

    _nothing_settled(disputed)


@pytest.mark.parametrize("how", HOWS)
@pytest.mark.parametrize("reason", ["", "  "])
def test_a_reason_is_required(
    disputed: Match, member: User, how: str, reason: str
) -> None:
    with pytest.raises(ReasonRequired):
        _settle(how, disputed, member, reason)

    _nothing_settled(disputed)


@pytest.mark.parametrize("how", HOWS)
def test_a_void_with_no_open_dispute_is_not_settled(
    event: Event, players: list[Player], member: User, how: str
) -> None:
    match = organizer_void(event_match(event, players, member), member)
    with pytest.raises(MatchStateError):
        _settle(how, match, member)

    dispute_void(match, actor=players[0].account)
    withdraw_void_dispute(match, actor=players[0].account)
    with pytest.raises(MatchStateError):
        _settle(how, match, member)

    assert not Match.objects.filter(corrects=match).exists()


@pytest.mark.parametrize("second", HOWS)
@pytest.mark.parametrize("first", HOWS)
def test_a_dispute_is_settled_once(
    disputed: Match, players: list[Player], member: User, first: str, second: str
) -> None:
    _settle(first, disputed, member)

    with pytest.raises(MatchStateError):
        _settle(second, disputed, member)
    with pytest.raises(MatchStateError):
        dispute_void(disputed, actor=players[1].account)

    assert _outcomes(disputed) == [first]
    assert len(events_of(disputed, AuditAction.MATCH_VOID_DISPUTE_OUTCOME)) == 1
    assert Match.objects.filter(corrects=disputed).count() == (first != "upheld")


# The same result recorded again before the settlement.


@pytest.mark.parametrize("status", [MatchStatus.PENDING, MatchStatus.CONFIRMED])
def test_an_exact_copy_blocks_the_restore_and_the_dispute_stays_open(
    event: Event,
    disputed: Match,
    players: list[Player],
    member: User,
    signals: SignalLog,
    status: str,
) -> None:
    copy = event_match(event, players, member)
    raw_update(copy, status=status)
    signals.confirmed.clear()

    with pytest.raises(DuplicateMatchError) as error:
        restore_voided_match(disputed, actor=member, reason=SETTLE_REASON)

    assert error.value.kind == DuplicateKind.DUPLICATE_MATCH
    assert error.value.existing_code == copy.public_code
    _nothing_settled(disputed)
    assert signals.confirmed == []
    # The organizer can still uphold it.
    uphold_void(disputed, actor=member, reason=SETTLE_REASON)
    assert _outcomes(disputed) == ["upheld"]


def test_a_near_copy_is_held_and_the_restored_match_keeps_its_place(
    event: Event,
    disputed: Match,
    players: list[Player],
    member: User,
    signals: SignalLog,
) -> None:
    near = event_match(event, players, member, games=OTHER_GAMES)
    signals.confirmed.clear()

    restored = restore_voided_match(disputed, actor=member, reason=SETTLE_REASON)

    flag = MatchFlag.objects.get(match=restored, reason=FlagReason.POSSIBLE_DUPLICATE)
    assert flag.duplicate_of == near
    assert not near.is_counted()
    assert not restored.is_counted()
    assert signals.changes(near) == ["hold"]

    expire_disputes_and_holds(now=datetime.now(UTC) + timedelta(days=4000))

    assert Match.objects.get(pk=near.pk).status == MatchStatus.VOIDED
    assert Match.objects.get(pk=restored.pk).is_counted()


# After the settlement.


@pytest.mark.parametrize("how", ["restored", "corrected"])
def test_a_member_who_played_never_undoes_the_settlement(
    event: Event,
    disputed: Match,
    players: list[Player],
    member: User,
    how: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "apps.matches.permissions.window_closed_after", lambda *a, **k: False
    )
    made = _settle(how, disputed, member)
    playing = member_of(event, players[0].account)

    with pytest.raises(MatchActionDenied):
        void_match(made, actor=playing, reason=REASON, as_organizer=True)
    with pytest.raises(MatchActionDenied):
        edit_match(
            made,
            actor=playing,
            reason=REASON,
            format=MatchFormat.DOUBLES,
            team_a=players[:2],
            team_b=players[2:],
            games=((11, 1), (11, 2)),
            played_on=WORKFLOW_PLAYED_ON,
            as_organizer=True,
        )
    raw_update(made, status=MatchStatus.PENDING)
    with pytest.raises((DuplicateMatchError, MatchPermissionDenied)):
        record_match(
            format=MatchFormat.DOUBLES,
            team_a=players[:2],
            team_b=players[2:],
            games=[(a, b) for _n, a, b in _games(made)],
            played_on=WORKFLOW_PLAYED_ON,
            submitted_by_user=playing,
            event=event,
        )
    assert Match.objects.get(pk=made.pk).status == MatchStatus.PENDING


def test_the_new_match_is_disputed_and_settled_the_usual_way(
    disputed: Match, players: list[Player], member: User
) -> None:
    restored = restore_voided_match(disputed, actor=member, reason=SETTLE_REASON)

    dispute_match(restored, actor=players[2].account)
    resolve_dispute(
        restored, actor=member, outcome=MatchStatus.VOIDED, reason=SETTLE_REASON
    )

    # That void answered a dispute, so it is not disputed here.
    with pytest.raises(MatchStateError):
        dispute_void(restored, actor=players[2].account)


def test_a_second_void_of_the_restored_match_may_be_disputed(
    disputed: Match, players: list[Player], member: User
) -> None:
    restored = restore_voided_match(disputed, actor=member, reason=SETTLE_REASON)
    organizer_void(restored, member)

    dispute_void(restored, actor=players[0].account)

    assert _outcomes(restored) == [""]
