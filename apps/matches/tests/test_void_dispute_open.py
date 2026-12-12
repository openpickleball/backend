"""Disputing an Organizer's void, and withdrawing that dispute (#586, ADR
0131). Made-up data only."""

from datetime import UTC, datetime, timedelta

import pytest
from django.utils import timezone

from apps.accounts.models import User
from apps.audit.models import AuditAction
from apps.events.models import Event
from apps.matches.models import (
    Match,
    MatchStatus,
    SubmissionBatch,
    VoidDispute,
    VoidDisputeOutcome,
)
from apps.matches.permissions import MatchActionDenied
from apps.matches.tests.conftest import SignalLog
from apps.matches.tests.factories import MatchFactory, raw_update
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
    dispute_match,
    dispute_void,
    expire_unconfirmed_matches,
    void_match,
    void_submission_batch,
    withdraw_dispute,
    withdraw_void_dispute,
)
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db


@pytest.fixture
def member(event: Event) -> User:
    return member_of(event)


@pytest.fixture
def voided(event: Event, players: list[Player], member: User) -> Match:
    return organizer_void(event_match(event, players, member), member)


def _rows(match: Match) -> list[tuple[int, str, bool]]:
    return [
        (row.player_id, row.outcome, row.closed_at is None)
        for row in VoidDispute.objects.filter(match=match).order_by("pk")
    ]


@pytest.mark.parametrize("who", [0, 1, 2, 3])
def test_any_player_of_the_match_disputes_its_void(
    voided: Match, players: list[Player], signals: SignalLog, who: int
) -> None:
    before = Match.objects.filter(pk=voided.pk).values().get()

    returned = dispute_void(voided, actor=players[who].account)

    assert returned.pk == voided.pk
    assert _rows(voided) == [(players[who].pk, "", True)]
    # The void stands while the dispute is open.
    assert Match.objects.filter(pk=voided.pk).values().get() == before
    assert not Match.objects.get(pk=voided.pk).is_counted()
    [event] = events_of(voided, AuditAction.MATCH_VOID_DISPUTE)
    assert event.actor_user == players[who].account
    assert (event.before, event.after, event.reason) == (
        None,
        {"void_dispute": "open"},
        "",
    )
    assert (signals.confirmed, signals.changed) == ([], [])


@pytest.mark.parametrize("age", [0, 30])
def test_the_window_holds_to_day_30(
    event: Event, players: list[Player], member: User, age: int
) -> None:
    match = organizer_void(event_match(event, players, member), member, days_ago=age)

    dispute_void(match, actor=players[0].account)

    assert len(_rows(match)) == 1


def test_day_31_is_too_late(event: Event, players: list[Player], member: User) -> None:
    match = organizer_void(event_match(event, players, member), member, days_ago=31)

    with pytest.raises(MatchStateError):
        dispute_void(match, actor=players[0].account)

    assert _rows(match) == []


def test_the_member_who_voided_may_dispute_as_a_player(
    event: Event, players: list[Player]
) -> None:
    playing = member_of(event, players[0].account)
    match = organizer_void(event_match(event, players, playing), playing)

    dispute_void(match, actor=playing)

    assert _rows(match) == [(players[0].pk, "", True)]


def _partner_like(match: Match, member: User, moderator: User) -> None:
    void_match(match, actor=member)


def _bulk(match: Match, member: User, moderator: User) -> None:
    batch = match.submission_batch
    assert batch is not None
    void_submission_batch(batch, actor=moderator, reason=REASON)


def _expired(match: Match, member: User, moderator: User) -> None:
    raw_update(match, status=MatchStatus.PENDING)
    assert expire_unconfirmed_matches(now=timezone.now() + timedelta(days=4000)) == 1


def _settled(match: Match, member: User, moderator: User) -> None:
    player = match.participants.all()[0].player
    dispute_match(match, actor=player.account)
    void_match(match, actor=member, reason=REASON, as_organizer=True)


def _corrected(match: Match, member: User, moderator: User) -> None:
    organizer_void(match, member)
    MatchFactory.create(corrects=match)


def _not_voided(match: Match, member: User, moderator: User) -> None:
    pass


@pytest.mark.parametrize(
    "end", [_partner_like, _bulk, _expired, _settled, _corrected, _not_voided]
)
def test_no_other_match_takes_a_void_dispute(
    event: Event,
    players: list[Player],
    member: User,
    moderator: User,
    settings: object,
    end: object,
) -> None:
    settings.MATCH_CONFIRMATION_EXPIRY_DAYS = 30  # type: ignore[attr-defined]
    batch = SubmissionBatch.objects.create(submitted_by_user=member, event=event)
    match = event_match(event, players, member, submission_batch=batch)
    end(match, member, moderator)  # type: ignore[operator]

    with pytest.raises(MatchStateError):
        dispute_void(match, actor=players[0].account)
    with pytest.raises(MatchStateError):
        withdraw_void_dispute(match, actor=players[0].account)

    assert _rows(match) == []
    assert events_of(match, AuditAction.MATCH_VOID_DISPUTE) == []


def test_someone_who_did_not_play_is_refused(
    voided: Match, member: User, moderator: User
) -> None:
    for actor in (member, moderator, PlayerFactory.create().account):
        with pytest.raises(MatchActionDenied):
            dispute_void(voided, actor=actor)
        with pytest.raises(MatchActionDenied):
            withdraw_void_dispute(voided, actor=actor)

    assert _rows(voided) == []


def test_an_inactive_player_is_refused(voided: Match, players: list[Player]) -> None:
    User.objects.filter(pk=players[0].account.pk).update(is_active=False)

    with pytest.raises(MatchActionDenied):
        dispute_void(voided, actor=players[0].account)


def test_a_player_disputes_when_no_one_can_settle(
    event: Event, voided: Match, players: list[Player]
) -> None:
    back_to_trial(event.organizer)
    dispute_void(voided, actor=players[0].account)
    unverify(event.organizer)
    dispute_void(voided, actor=players[1].account)

    assert len(_rows(voided)) == 2


def test_a_dispute_withdrawn_before_the_void_does_not_stop_one(
    event: Event, players: list[Player], member: User
) -> None:
    match = event_match(event, players, member)
    dispute_match(match, actor=players[0].account)
    withdraw_dispute(match, actor=players[0].account)
    organizer_void(match, member)

    dispute_void(match, actor=players[0].account)

    assert _rows(match) == [(players[0].pk, "", True)]


def test_a_repeat_changes_nothing(voided: Match, players: list[Player]) -> None:
    dispute_void(voided, actor=players[0].account)
    dispute_void(voided, actor=players[0].account)

    assert _rows(voided) == [(players[0].pk, "", True)]
    assert len(events_of(voided, AuditAction.MATCH_VOID_DISPUTE)) == 1


def test_one_withdrawal_leaves_another_dispute_open(
    voided: Match, players: list[Player], signals: SignalLog
) -> None:
    dispute_void(voided, actor=players[0].account)
    dispute_void(voided, actor=players[2].account)

    withdraw_void_dispute(voided, actor=players[0].account)
    withdraw_void_dispute(voided, actor=players[0].account)

    assert _rows(voided) == [
        (players[0].pk, "withdrawn", False),
        (players[2].pk, "", True),
    ]
    [event] = events_of(voided, AuditAction.MATCH_VOID_DISPUTE_WITHDRAW)
    assert event.actor_user == players[0].account
    assert (event.before, event.after) == (
        {"void_dispute": "open"},
        {"void_dispute": "withdrawn"},
    )
    assert Match.objects.get(pk=voided.pk).status == MatchStatus.VOIDED
    assert (signals.confirmed, signals.changed) == ([], [])


def test_a_player_who_withdrew_never_disputes_again_and_another_still_may(
    voided: Match, players: list[Player]
) -> None:
    dispute_void(voided, actor=players[0].account)
    withdraw_void_dispute(voided, actor=players[0].account)

    dispute_void(voided, actor=players[0].account)
    dispute_void(voided, actor=players[1].account)

    assert _rows(voided) == [
        (players[0].pk, "withdrawn", False),
        (players[1].pk, "", True),
    ]
    assert len(events_of(voided, AuditAction.MATCH_VOID_DISPUTE)) == 2


def test_a_player_with_no_dispute_has_none_to_withdraw(
    voided: Match, players: list[Player]
) -> None:
    dispute_void(voided, actor=players[0].account)

    with pytest.raises(MatchStateError):
        withdraw_void_dispute(voided, actor=players[1].account)


@pytest.mark.parametrize(
    "outcome", [VoidDisputeOutcome.UPHELD, VoidDisputeOutcome.EXPIRED]
)
def test_a_settled_or_expired_dispute_is_final_for_every_player(
    voided: Match, players: list[Player], outcome: str
) -> None:
    VoidDispute.objects.create(
        match=voided,
        player=players[0],
        outcome=outcome,
        closed_at=datetime(2026, 6, 2, tzinfo=UTC),
    )

    for player in players:
        with pytest.raises(MatchStateError):
            dispute_void(voided, actor=player.account)
        with pytest.raises(MatchStateError):
            withdraw_void_dispute(voided, actor=player.account)

    assert len(_rows(voided)) == 1


def test_the_events_hold_no_name(
    voided: Match, event: Event, players: list[Player]
) -> None:
    dispute_void(voided, actor=players[0].account)
    withdraw_void_dispute(voided, actor=players[0].account)

    for stored in events_of(voided):
        text = f"{stored.before}{stored.after}"
        assert event.name not in text
        assert all(player.display_name not in text for player in players)
