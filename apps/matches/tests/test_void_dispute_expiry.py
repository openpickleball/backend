"""Expiring an unsettled dispute of an Organizer's void (#586, ADR 0131).

A case whose oldest open dispute is older than
``MATCH_DISPUTE_EXPIRY_DAYS`` closes and the void stands. Made-up data
only.
"""

import logging
from datetime import datetime, timedelta

import pytest
from celery.exceptions import SoftTimeLimitExceeded
from django.utils import timezone
from pytest_django.fixtures import Settings

from apps.accounts.models import User
from apps.audit.models import AuditAction
from apps.events.models import Event
from apps.matches import workflow
from apps.matches.models import Match, MatchStatus, VoidDispute
from apps.matches.tasks import expire_disputes_and_holds as expire_task
from apps.matches.tests.conftest import SignalLog
from apps.matches.tests.factories import MatchFactory
from apps.matches.tests.test_fix_service_lineup_locks import (
    _key,
    _other_session_holds,
)
from apps.matches.tests.void_dispute_builders import (
    age_disputes,
    event_match,
    events_of,
    member_of,
    organizer_void,
)
from apps.matches.workflow import (
    ExpiryFailed,
    MatchStateError,
    dispute_void,
    expire_disputes_and_holds,
    uphold_void,
    withdraw_void_dispute,
)
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _default_period(settings: Settings) -> None:
    settings.MATCH_DISPUTE_EXPIRY_DAYS = 30


@pytest.fixture
def member(event: Event) -> User:
    return member_of(event)


@pytest.fixture
def disputed(event: Event, players: list[Player], member: User) -> Match:
    match = organizer_void(event_match(event, players, member), member)
    return dispute_void(match, actor=players[0].account)


def _days_ago(days: float) -> datetime:
    return timezone.now() - timedelta(days=days)


def _outcomes(match: Match) -> list[str]:
    return list(
        VoidDispute.objects.filter(match=match)
        .order_by("pk")
        .values_list("outcome", flat=True)
    )


def test_an_old_case_expires_once_and_the_void_stands(
    disputed: Match, players: list[Player], signals: SignalLog
) -> None:
    before = Match.objects.filter(pk=disputed.pk).values().get()
    age_disputes(disputed, _days_ago(31))
    # A player who joined later: the case expires as one.
    dispute_void(disputed, actor=players[1].account)

    assert expire_disputes_and_holds() == 1

    assert _outcomes(disputed) == ["expired", "expired"]
    assert Match.objects.filter(pk=disputed.pk).values().get() == before
    [event] = events_of(disputed, AuditAction.MATCH_VOID_DISPUTE_EXPIRE)
    assert event.actor_user is None
    assert event.actor_application is None
    assert (event.before, event.after, event.reason) == (
        {"void_dispute": "open"},
        {"void_dispute": "expired"},
        "",
    )
    assert events_of(disputed, AuditAction.MATCH_EXPIRE) == []
    assert (signals.confirmed, signals.changed) == ([], [])

    assert expire_disputes_and_holds() == 0
    assert len(events_of(disputed, AuditAction.MATCH_VOID_DISPUTE_EXPIRE)) == 1


def test_a_case_within_the_period_stays_open(disputed: Match) -> None:
    age_disputes(disputed, _days_ago(29.9))

    assert expire_disputes_and_holds() == 0

    assert _outcomes(disputed) == [""]


def test_the_period_runs_from_the_oldest_dispute_still_open(
    disputed: Match, players: list[Player]
) -> None:
    dispute_void(disputed, actor=players[1].account)
    VoidDispute.objects.filter(match=disputed, player=players[0]).update(
        created_at=_days_ago(40)
    )
    withdraw_void_dispute(disputed, actor=players[0].account)

    assert expire_disputes_and_holds() == 0

    assert _outcomes(disputed) == ["withdrawn", ""]


def test_an_expired_case_is_final(
    disputed: Match, players: list[Player], member: User
) -> None:
    age_disputes(disputed, _days_ago(31))
    expire_disputes_and_holds()

    with pytest.raises(MatchStateError):
        dispute_void(disputed, actor=players[1].account)
    with pytest.raises(MatchStateError):
        uphold_void(disputed, actor=member, reason="Made-up reason.")


def test_a_case_held_by_another_session_waits_for_the_next_run() -> None:
    # Built by the factory, so this transaction holds none of its locks.
    match: Match = MatchFactory.create(status=MatchStatus.VOIDED)
    VoidDispute.objects.create(match=match, player=PlayerFactory.create())
    age_disputes(match, _days_ago(31))

    with _other_session_holds(_key(match)):
        assert expire_disputes_and_holds() == 0
    assert _outcomes(match) == [""]

    assert expire_disputes_and_holds() == 1


def test_one_failed_case_is_logged_by_id_and_the_others_expire(
    event: Event,
    disputed: Match,
    member: User,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    others = [PlayerFactory.create() for _ in range(4)]
    second = organizer_void(event_match(event, others, member), member)
    dispute_void(second, actor=others[0].account)
    for match in (disputed, second):
        age_disputes(match, _days_ago(31))
    original = workflow._open_void_disputes

    def failing(locked: Match) -> list[VoidDispute]:
        if locked.pk == disputed.pk:
            raise RuntimeError("made-up failure text")
        return original(locked)

    monkeypatch.setattr(workflow, "_open_void_disputes", failing)

    with (
        caplog.at_level(logging.ERROR, logger="apps.matches.workflow"),
        pytest.raises(ExpiryFailed) as error,
    ):
        expire_disputes_and_holds()

    assert error.value.failed == 1
    assert _outcomes(disputed) == [""]
    assert _outcomes(second) == ["expired"]
    assert f"Could not expire match {disputed.pk}." in caplog.text
    assert "made-up failure text" not in caplog.text


def test_an_expired_case_closes_at_the_run_s_own_time(disputed: Match) -> None:
    now = timezone.now() + timedelta(days=31)

    assert expire_disputes_and_holds(now) == 1

    assert VoidDispute.objects.get(match=disputed).closed_at == now


def test_the_run_logs_the_void_disputes_it_closed(
    disputed: Match, caplog: pytest.LogCaptureFixture
) -> None:
    age_disputes(disputed, _days_ago(31))

    with caplog.at_level(logging.INFO, logger="apps.matches.workflow"):
        expire_disputes_and_holds()

    assert (
        "Voided 0 disputed or held matches and closed 1 void disputes."
        in caplog.messages
    )


def test_the_soft_time_limit_stops_the_run(
    disputed: Match, monkeypatch: pytest.MonkeyPatch
) -> None:
    age_disputes(disputed, _days_ago(31))

    def out_of_time(locked: Match) -> list[VoidDispute]:
        raise SoftTimeLimitExceeded

    monkeypatch.setattr(workflow, "_open_void_disputes", out_of_time)

    with pytest.raises(SoftTimeLimitExceeded):
        expire_disputes_and_holds()


def test_the_daily_task_expires_a_case(disputed: Match) -> None:
    age_disputes(disputed, _days_ago(31))

    assert expire_task() == 1

    assert Match.objects.get(pk=disputed.pk).status == MatchStatus.VOIDED
    assert _outcomes(disputed) == ["expired"]
