"""The trial of a newly verified Organizer (#371, ADR 0064).

Every verification starts a trial. The daily task ends it only once
enough trial matches are confirmed, enough days have passed since the
verification, and no match of its Events is disputed or held by an open
possible duplicate flag. Made-up data only.
"""

from datetime import date, datetime, timedelta

import pytest
from django.contrib.auth.models import Permission
from django.test import override_settings
from django.utils import timezone

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs import tasks
from apps.clubs.models import Organizer
from apps.clubs.services import unverify_organizer, verify_organizer
from apps.clubs.tests.factories import (
    OrganizerFactory,
    OrganizerMemberFactory,
    qualify_for_verify,
    verified_organizer,
)
from apps.clubs.trials import (
    end_organizer_trials,
    trial_complete,
    trial_progress,
)
from apps.events.models import Event
from apps.events.tests.factories import EventFactory
from apps.matches.models import Match, MatchFormat
from apps.matches.services import record_match
from apps.matches.workflow import confirm_match, dispute_match
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

DAYS = 30


def _verifier() -> User:
    account: User = UserFactory.create()
    account.user_permissions.add(
        Permission.objects.get(
            content_type__app_label="clubs", codename="verify_organizer"
        )
    )
    return account


def _member(organizer: Organizer) -> User:
    account: User = UserFactory.create()
    OrganizerMemberFactory.create(organizer=organizer, account=account)
    return account


def _record(event: Event, submitter: User, players: list[Player], day: int) -> Match:
    return record_match(
        format=MatchFormat.DOUBLES,
        team_a=players[:2],
        team_b=players[2:],
        games=((11, 7), (11, 9)),
        played_on=date(2026, 1, 1) + timedelta(days=day),
        submitted_by_user=submitter,
        event=event,
    ).match


def _confirm_by_players(match: Match, players: list[Player]) -> None:
    confirm_match(match, actor=players[0].account)
    confirm_match(match, actor=players[2].account)


@pytest.fixture
def players() -> list[Player]:
    return [PlayerFactory.create() for _ in range(4)]


@pytest.fixture
def organizer() -> Organizer:
    return verified_organizer(trial=True, evidence_level="strong")


@pytest.fixture
def event(organizer: Organizer) -> Event:
    made: Event = EventFactory.create(organizer=organizer)
    return made


@pytest.fixture
def member(organizer: Organizer) -> User:
    return _member(organizer)


def _later(organizer: Organizer, days: int = DAYS) -> datetime:
    assert organizer.verified_at is not None
    return organizer.verified_at + timedelta(days=days, seconds=1)


def _two_confirmed(event: Event, member: User, players: list[Player]) -> None:
    for day in range(2):
        _confirm_by_players(_record(event, member, players, day), players)


# Starting a trial


def test_verifying_starts_a_trial() -> None:
    organizer = verified_organizer(trial=True, evidence_level="strong")
    organizer.refresh_from_db()
    assert organizer.in_trial
    assert organizer.trial_ended_at is None
    assert organizer.trial_days is None
    assert Organizer.objects.get(pk=organizer.pk).in_trial


def test_an_unverified_organizer_is_not_in_trial() -> None:
    organizer = OrganizerFactory.create()
    assert not organizer.in_trial
    assert not Organizer.objects.get(pk=organizer.pk).in_trial


def test_a_moderator_gives_a_longer_trial() -> None:
    organizer = OrganizerFactory.create()
    qualify_for_verify(organizer, evidence_level="strong")
    verify_organizer(
        organizer, actor=_verifier(), trial_days=DAYS + 15, evidence_level="strong"
    )
    organizer.refresh_from_db()
    assert organizer.trial_days == DAYS + 15
    event = AuditEvent.objects.get(action=AuditAction.ORGANIZER_VERIFY)
    assert event.after is not None
    assert event.after["trial_days"] == DAYS + 15


@pytest.mark.parametrize("days", [DAYS - 1, 0, -5, 36501])
def test_a_trial_shorter_than_the_setting_is_refused(days: int) -> None:
    organizer = OrganizerFactory.create()
    qualify_for_verify(organizer, evidence_level="strong")
    with pytest.raises(ValueError, match="longer trial"):
        verify_organizer(
            organizer, actor=_verifier(), trial_days=days, evidence_level="strong"
        )
    organizer.refresh_from_db()
    assert organizer.verified_at is None
    assert not AuditEvent.objects.filter(action=AuditAction.ORGANIZER_VERIFY).exists()


# Ending a trial


@override_settings(ORGANIZER_TRIAL_MATCHES=2)
def test_the_trial_ends_when_every_condition_holds(
    organizer: Organizer, event: Event, member: User, players: list[Player]
) -> None:
    _two_confirmed(event, member, players)
    now = _later(organizer)
    assert trial_complete(organizer, now=now)
    assert end_organizer_trials(now=now) == 1
    organizer.refresh_from_db()
    assert organizer.trial_ended_at == now
    assert not organizer.in_trial
    [ended] = AuditEvent.objects.filter(action=AuditAction.ORGANIZER_TRIAL_END)
    assert ended.actor_user is None
    assert ended.target_object_id == str(organizer.pk)
    # Running again changes nothing.
    assert end_organizer_trials(now=now) == 0
    assert (
        AuditEvent.objects.filter(action=AuditAction.ORGANIZER_TRIAL_END).count() == 1
    )


@override_settings(ORGANIZER_TRIAL_MATCHES=2)
def test_too_few_confirmed_matches_keep_the_trial(
    organizer: Organizer, event: Event, member: User, players: list[Player]
) -> None:
    _confirm_by_players(_record(event, member, players, 0), players)
    # Pending: recorded but not confirmed.
    _record(event, member, players, 1)
    assert end_organizer_trials(now=_later(organizer)) == 0
    organizer.refresh_from_db()
    assert organizer.in_trial


@override_settings(ORGANIZER_TRIAL_MATCHES=2)
def test_too_few_days_keep_the_trial(
    organizer: Organizer, event: Event, member: User, players: list[Player]
) -> None:
    _two_confirmed(event, member, players)
    assert end_organizer_trials(now=_later(organizer, DAYS - 1)) == 0
    organizer.refresh_from_db()
    assert organizer.in_trial


@override_settings(ORGANIZER_TRIAL_MATCHES=2)
def test_a_longer_trial_is_honored(players: list[Player]) -> None:
    organizer = OrganizerFactory.create()
    qualify_for_verify(organizer, evidence_level="strong")
    verify_organizer(
        organizer, actor=_verifier(), trial_days=DAYS + 10, evidence_level="strong"
    )
    organizer.refresh_from_db()
    event: Event = EventFactory.create(organizer=organizer)
    member = _member(organizer)
    _two_confirmed(event, member, players)
    assert end_organizer_trials(now=_later(organizer)) == 0
    assert end_organizer_trials(now=_later(organizer, DAYS + 10)) == 1


@override_settings(ORGANIZER_TRIAL_MATCHES=2)
def test_a_disputed_match_keeps_the_trial(
    organizer: Organizer, event: Event, member: User, players: list[Player]
) -> None:
    _two_confirmed(event, member, players)
    disputed = _record(event, member, players, 5)
    dispute_match(disputed, actor=players[0].account)
    assert end_organizer_trials(now=_later(organizer)) == 0
    organizer.refresh_from_db()
    assert organizer.in_trial


@override_settings(ORGANIZER_TRIAL_MATCHES=2)
def test_an_open_duplicate_hold_keeps_the_trial(
    organizer: Organizer, event: Event, member: User, players: list[Player]
) -> None:
    _two_confirmed(event, member, players)
    # Same teams and date as the first match, other scores: a near
    # duplicate, flagged and held.
    record_match(
        format=MatchFormat.DOUBLES,
        team_a=players[:2],
        team_b=players[2:],
        games=((11, 5), (11, 3)),
        played_on=date(2026, 1, 1),
        submitted_by_user=players[0].account,
    )
    assert end_organizer_trials(now=_later(organizer)) == 0
    organizer.refresh_from_db()
    assert organizer.in_trial


@override_settings(ORGANIZER_TRIAL_MATCHES=2)
def test_matches_before_the_current_verification_do_not_count(
    organizer: Organizer, event: Event, member: User, players: list[Player]
) -> None:
    _two_confirmed(event, member, players)
    moderator = _verifier()
    unverify_organizer(organizer, actor=moderator)
    qualify_for_verify(organizer, evidence_level="strong")
    verify_organizer(organizer, actor=moderator, evidence_level="strong")
    organizer.refresh_from_db()
    assert organizer.in_trial
    progress = trial_progress(organizer)
    assert progress.confirmed_matches == 0
    assert end_organizer_trials(now=_later(organizer)) == 0


@override_settings(ORGANIZER_TRIAL_MATCHES=2)
def test_verifying_again_starts_a_new_trial(
    organizer: Organizer, event: Event, member: User, players: list[Player]
) -> None:
    _two_confirmed(event, member, players)
    end_organizer_trials(now=_later(organizer))
    organizer.refresh_from_db()
    assert not organizer.in_trial
    moderator = _verifier()
    unverify_organizer(organizer, actor=moderator)
    organizer.refresh_from_db()
    assert organizer.trial_ended_at is None
    qualify_for_verify(organizer, evidence_level="strong")
    verify_organizer(organizer, actor=moderator, evidence_level="strong")
    organizer.refresh_from_db()
    assert organizer.in_trial
    assert Organizer.objects.get(pk=organizer.pk).in_trial


def test_an_unverified_organizer_is_never_ended() -> None:
    OrganizerFactory.create()
    assert end_organizer_trials(now=timezone.now() + timedelta(days=400)) == 0


@override_settings(ORGANIZER_TRIAL_MATCHES=2)
def test_the_task_runs_the_trial_end(
    organizer: Organizer, event: Event, member: User, players: list[Player]
) -> None:
    _two_confirmed(event, member, players)
    organizer.verified_at = timezone.now() - timedelta(days=DAYS + 1)
    organizer.save(update_fields=["verified_at"])
    assert tasks.end_organizer_trials() == 1


# Progress


@override_settings(ORGANIZER_TRIAL_MATCHES=3)
def test_progress_counts_confirmed_trial_matches(
    organizer: Organizer, event: Event, member: User, players: list[Player]
) -> None:
    _two_confirmed(event, member, players)
    _record(event, member, players, 7)
    progress = trial_progress(organizer)
    assert progress.in_trial
    assert progress.confirmed_matches == 2
    assert progress.matches_required == 3
    assert organizer.verified_at is not None
    assert progress.earliest_end == organizer.verified_at + timedelta(days=DAYS)


def test_progress_of_an_organizer_out_of_its_trial() -> None:
    organizer = verified_organizer()
    progress = trial_progress(organizer)
    assert not progress.in_trial
    assert progress.earliest_end is None


def test_progress_of_an_unverified_organizer() -> None:
    progress = trial_progress(OrganizerFactory.create())
    assert not progress.in_trial
    assert progress.confirmed_matches == 0
    assert progress.earliest_end is None
