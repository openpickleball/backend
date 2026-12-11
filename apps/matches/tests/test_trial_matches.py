"""Matches recorded during an Organizer's trial (#371, ADR 0064).

While an Organizer is in its trial, a match recorded for one of its
Events is created pending and moves no rating until a player on each
team confirms it. The Organizer and its applications never confirm it
alone. These tests cover each recording path and the hard rule 8 bypass
attempts. Made-up data only.
"""

from collections.abc import Callable, Iterator
from datetime import date, timedelta
from typing import Any
from unittest import mock

import pytest
from django.contrib.auth.models import Permission
from django.contrib.contenttypes.models import ContentType
from django.test import override_settings
from django.utils import timezone

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs.models import Organizer
from apps.clubs.services import unverify_organizer, verify_organizer
from apps.clubs.tests.factories import (
    OrganizerMemberFactory,
    qualify_for_verify,
    verified_organizer,
)
from apps.clubs.trials import end_organizer_trials
from apps.events.models import Event
from apps.events.tests.factories import EventFactory
from apps.matches import tasks
from apps.matches.models import Match, MatchFormat, MatchStatus, ResultsFile
from apps.matches.permissions import (
    MatchActionDenied,
    can_confirm_as_organizer,
    settles_dispute,
    vouch_level,
)
from apps.matches.results_files import process_results_file
from apps.matches.services import DuplicateMatchError, record_match
from apps.matches.tests.conftest import WORKFLOW_GAMES, WORKFLOW_PLAYED_ON, SignalLog
from apps.matches.tests.results_file_builders import row, upload
from apps.matches.workflow import (
    MatchStateError,
    confirm_match,
    dispute_match,
    edit_match,
    expire_unconfirmed_matches,
    organizer_disputes,
    vouchable_holds,
)
from apps.partners.models import PartnerApplication
from apps.partners.tests.factories import (
    OrganizerApplicationGrantFactory,
    approved_application,
)
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

Capture = Callable[..., Any]


@pytest.fixture(autouse=True)
def no_results_file_queue() -> Iterator[Any]:
    # The CSV tests call processing directly.
    with mock.patch.object(tasks.process_results_file, "delay") as patched:
        yield patched


@pytest.fixture
def ratings_queue() -> Iterator[mock.MagicMock]:
    """The live rating update task, patched, so a test sees each queue."""
    from apps.ratings.tasks import update_ratings_for_match

    with mock.patch.object(update_ratings_for_match, "delay") as patched:
        yield patched


@pytest.fixture
def trial_organizer() -> Organizer:
    # Strong evidence, so the trial is ORGANIZER_TRIAL_DAYS long (#372).
    return verified_organizer(trial=True, evidence_level="strong")


@pytest.fixture
def trial_event(trial_organizer: Organizer) -> Event:
    made: Event = EventFactory.create(organizer=trial_organizer)
    return made


def _member_of(organizer: Organizer) -> User:
    account: User = UserFactory.create()
    OrganizerMemberFactory.create(organizer=organizer, account=account)
    return account


@pytest.fixture
def member(trial_organizer: Organizer) -> User:
    return _member_of(trial_organizer)


def _record(
    event: Event,
    players: list[Player],
    *,
    user: User | None = None,
    application: PartnerApplication | None = None,
    games: tuple[tuple[int, int], ...] = WORKFLOW_GAMES,
    played_on: date = WORKFLOW_PLAYED_ON,
) -> Match:
    return record_match(
        format=MatchFormat.DOUBLES,
        team_a=players[:2],
        team_b=players[2:],
        games=games,
        played_on=played_on,
        submitted_by_user=user,
        submitted_by_application=application,
        event=event,
    ).match


def _confirm_events(match: Match) -> int:
    return AuditEvent.objects.filter(
        action=AuditAction.MATCH_CONFIRM,
        target_content_type=ContentType.objects.get_for_model(Match),
        target_object_id=str(match.pk),
    ).count()


def _assert_held_back(match: Match, signals: SignalLog) -> None:
    match.refresh_from_db()
    assert match.status == MatchStatus.PENDING
    assert match.organizer_trial
    assert not Match.objects.counted().filter(pk=match.pk).exists()
    assert _confirm_events(match) == 0
    assert match.pk not in signals.confirmed


# Every recording path


def test_a_members_match_is_pending_and_queues_no_rating(
    trial_event: Event,
    member: User,
    players: list[Player],
    signals: SignalLog,
    ratings_queue: mock.MagicMock,
    django_capture_on_commit_callbacks: Capture,
) -> None:
    with django_capture_on_commit_callbacks(execute=True):
        match = _record(trial_event, players, user=member)
    _assert_held_back(match, signals)
    ratings_queue.assert_not_called()


def test_an_owned_applications_match_is_pending(
    trial_organizer: Organizer,
    trial_event: Event,
    players: list[Player],
    signals: SignalLog,
    ratings_queue: mock.MagicMock,
    django_capture_on_commit_callbacks: Capture,
) -> None:
    application = approved_application(organizer=trial_organizer)
    with django_capture_on_commit_callbacks(execute=True):
        match = _record(trial_event, players, application=application)
    _assert_held_back(match, signals)
    ratings_queue.assert_not_called()


def test_a_granted_applications_match_is_pending(
    trial_organizer: Organizer,
    trial_event: Event,
    players: list[Player],
    signals: SignalLog,
    ratings_queue: mock.MagicMock,
    django_capture_on_commit_callbacks: Capture,
) -> None:
    application = approved_application()
    OrganizerApplicationGrantFactory.create(
        organizer=trial_organizer, application=application
    )
    with django_capture_on_commit_callbacks(execute=True):
        match = _record(trial_event, players, application=application)
    _assert_held_back(match, signals)
    ratings_queue.assert_not_called()


def test_a_csv_uploads_matches_are_pending(
    trial_event: Event,
    member: User,
    signals: SignalLog,
    ratings_queue: mock.MagicMock,
    django_capture_on_commit_callbacks: Capture,
) -> None:
    a, b, c, d = (PlayerFactory.create() for _ in range(4))
    results_file: ResultsFile = upload(
        member, trial_event, [row(a, b, 5), row(c, d, 7)]
    )
    with django_capture_on_commit_callbacks(execute=True):
        process_results_file(results_file.pk)
    matches = list(Match.objects.filter(event=trial_event))
    assert len(matches) == 2
    for match in matches:
        _assert_held_back(match, signals)
    ratings_queue.assert_not_called()


def test_a_match_after_the_trial_counts_at_once(
    players: list[Player], signals: SignalLog
) -> None:
    event = EventFactory.create(organizer=verified_organizer())
    match = _record(event, players, user=_member_of(event.organizer))
    assert match.status == MatchStatus.CONFIRMED
    assert not match.organizer_trial
    assert match.pk in signals.confirmed


def test_a_trial_match_still_gets_unusual_submission_flags(
    trial_event: Event, member: User, players: list[Player]
) -> None:
    match = _record(trial_event, players, user=member)
    assert match.flags.filter(
        reason="unusual_submission", rule="first_matches"
    ).exists()


# Players confirm it


def test_a_player_on_each_team_confirms_a_trial_match(
    trial_event: Event,
    member: User,
    players: list[Player],
    signals: SignalLog,
    ratings_queue: mock.MagicMock,
    django_capture_on_commit_callbacks: Capture,
) -> None:
    match = _record(trial_event, players, user=member)
    with django_capture_on_commit_callbacks(execute=True):
        confirm_match(match, actor=players[0].account)
    match.refresh_from_db()
    assert match.status == MatchStatus.PENDING
    ratings_queue.assert_not_called()
    with django_capture_on_commit_callbacks(execute=True):
        confirm_match(match, actor=players[3].account)
    match.refresh_from_db()
    assert match.status == MatchStatus.CONFIRMED
    assert Match.objects.counted().filter(pk=match.pk).exists()
    assert signals.confirmed.count(match.pk) == 1
    ratings_queue.assert_called_once_with(match.pk)


# The Organizer cannot confirm alone


def test_a_member_cannot_confirm_a_trial_match_alone(
    trial_event: Event, member: User, players: list[Player]
) -> None:
    match = _record(trial_event, players, user=member)
    assert not can_confirm_as_organizer(member, match)
    with pytest.raises(MatchActionDenied):
        confirm_match(match, actor=member)
    match.refresh_from_db()
    assert match.status == MatchStatus.PENDING


def test_an_application_cannot_confirm_a_trial_match_alone(
    trial_organizer: Organizer, trial_event: Event, players: list[Player]
) -> None:
    application = approved_application(organizer=trial_organizer)
    match = _record(trial_event, players, application=application)
    assert not can_confirm_as_organizer(application, match)
    with pytest.raises(MatchActionDenied):
        confirm_match(match, actor=application)


def test_a_member_who_plays_confirms_only_for_their_team(
    trial_organizer: Organizer, trial_event: Event, players: list[Player]
) -> None:
    playing_member = players[0].account
    OrganizerMemberFactory.create(organizer=trial_organizer, account=playing_member)
    match = _record(trial_event, players, user=playing_member)
    confirm_match(match, actor=playing_member)
    match.refresh_from_db()
    assert match.status == MatchStatus.PENDING
    confirm_match(match, actor=players[2].account)
    match.refresh_from_db()
    assert match.status == MatchStatus.CONFIRMED


def test_a_trial_match_stays_unconfirmable_after_the_trial(
    trial_organizer: Organizer,
    trial_event: Event,
    member: User,
    players: list[Player],
) -> None:
    match = _record(trial_event, players, user=member)
    trial_organizer.trial_ended_at = timezone.now()
    trial_organizer.save(update_fields=["trial_ended_at"])
    assert not can_confirm_as_organizer(member, match)
    with pytest.raises(MatchActionDenied):
        confirm_match(match, actor=member)


def test_an_older_match_is_not_settled_by_the_organizer_in_trial(
    players: list[Player],
) -> None:
    # A disputed Event match from before the trial, then the Organizer is
    # verified again: the new trial refuses its Organizer level too.
    organizer = verified_organizer()
    event = EventFactory.create(organizer=organizer)
    member = _member_of(organizer)
    moderator = UserFactory.create()
    moderator.user_permissions.add(
        Permission.objects.get(
            content_type__app_label="clubs", codename="verify_organizer"
        )
    )
    match = _record(event, players, user=member)
    dispute_match(match, actor=players[0].account)
    unverify_organizer(organizer, actor=moderator)
    qualify_for_verify(organizer)
    verify_organizer(organizer, actor=moderator, evidence_level="basic")
    assert not can_confirm_as_organizer(member, match)
    assert not settles_dispute(member, match)


def test_a_disputed_trial_match_is_not_settled_by_the_organizer(
    trial_event: Event, member: User, players: list[Player]
) -> None:
    match = _record(trial_event, players, user=member)
    dispute_match(match, actor=players[0].account)
    assert not settles_dispute(member, match)
    assert not organizer_disputes(member).filter(pk=match.pk).exists()


def test_a_held_trial_match_is_not_vouched_for_by_the_organizer(
    trial_event: Event, member: User, players: list[Player]
) -> None:
    match = _record(trial_event, players, user=member)
    _record(trial_event, players, user=member, games=((11, 2), (11, 3)))
    assert vouch_level(member, match) is None
    assert not vouchable_holds(member).filter(pk=match.pk).exists()


# Duplicates


def test_an_exact_duplicate_from_the_trial_organizer_does_not_confirm(
    trial_event: Event, member: User, players: list[Player], signals: SignalLog
) -> None:
    match = _record(trial_event, players, user=member)
    with pytest.raises(DuplicateMatchError):
        _record(trial_event, players, user=_member_of(trial_event.organizer))
    _assert_held_back(match, signals)


def test_an_exact_duplicate_from_its_application_does_not_confirm(
    trial_organizer: Organizer,
    trial_event: Event,
    member: User,
    players: list[Player],
    signals: SignalLog,
) -> None:
    match = _record(trial_event, players, user=member)
    application = approved_application(organizer=trial_organizer)
    with pytest.raises(DuplicateMatchError):
        _record(trial_event, players, application=application)
    _assert_held_back(match, signals)


def test_a_trial_organizers_duplicate_does_not_confirm_a_self_submission(
    trial_event: Event, member: User, players: list[Player], signals: SignalLog
) -> None:
    pending = record_match(
        format=MatchFormat.DOUBLES,
        team_a=players[:2],
        team_b=players[2:],
        games=WORKFLOW_GAMES,
        played_on=WORKFLOW_PLAYED_ON,
        submitted_by_user=players[0].account,
    ).match
    with pytest.raises(DuplicateMatchError):
        _record(trial_event, players, user=member)
    pending.refresh_from_db()
    assert pending.status == MatchStatus.PENDING


def test_a_trusted_organizers_duplicate_does_not_confirm_a_trial_match(
    trial_event: Event, member: User, players: list[Player], signals: SignalLog
) -> None:
    match = _record(trial_event, players, user=member)
    # A second, trusted Organizer with the same member.
    other = verified_organizer()
    OrganizerMemberFactory.create(organizer=other, account=member)
    other_event = EventFactory.create(organizer=other)
    with pytest.raises(DuplicateMatchError):
        _record(other_event, players, user=member)
    _assert_held_back(match, signals)


def test_a_second_organizer_with_the_same_members_has_its_own_trial(
    trial_organizer: Organizer, member: User, players: list[Player]
) -> None:
    trusted = verified_organizer()
    OrganizerMemberFactory.create(organizer=trusted, account=member)
    second = verified_organizer(trial=True)
    OrganizerMemberFactory.create(organizer=second, account=member)
    match = _record(EventFactory.create(organizer=second), players, user=member)
    assert match.status == MatchStatus.PENDING
    assert match.organizer_trial
    assert not can_confirm_as_organizer(member, match)


# Corrections


def test_a_correction_during_the_trial_is_pending(
    players: list[Player], signals: SignalLog
) -> None:
    organizer = verified_organizer()
    event = EventFactory.create(organizer=organizer)
    member = _member_of(organizer)
    match = _record(event, players, user=member)
    assert match.status == MatchStatus.CONFIRMED
    # The Organizer is verified again: a new trial.
    moderator = UserFactory.create()
    moderator.user_permissions.add(
        Permission.objects.get(
            content_type__app_label="clubs", codename="verify_organizer"
        )
    )
    unverify_organizer(organizer, actor=moderator)
    qualify_for_verify(organizer)
    verify_organizer(organizer, actor=moderator, evidence_level="basic")
    corrected = edit_match(
        match,
        actor=member,
        format=MatchFormat.DOUBLES,
        team_a=players[:2],
        team_b=players[2:],
        games=((11, 1), (11, 2)),
        played_on=WORKFLOW_PLAYED_ON,
    )
    assert corrected.status == MatchStatus.PENDING
    assert corrected.organizer_trial
    assert corrected.pk not in signals.confirmed
    assert not Match.objects.counted().filter(pk=corrected.pk).exists()


def test_a_correction_of_a_trial_match_after_the_trial_is_pending(
    trial_organizer: Organizer,
    trial_event: Event,
    member: User,
    players: list[Player],
) -> None:
    match = _record(trial_event, players, user=member)
    trial_organizer.trial_ended_at = timezone.now()
    trial_organizer.save(update_fields=["trial_ended_at"])
    corrected = edit_match(
        match,
        actor=member,
        format=MatchFormat.DOUBLES,
        team_a=players[:2],
        team_b=players[2:],
        games=((11, 1), (11, 2)),
        played_on=WORKFLOW_PLAYED_ON,
    )
    assert corrected.status == MatchStatus.PENDING
    assert corrected.organizer_trial


def test_the_organizer_cannot_edit_a_disputed_trial_match(
    trial_event: Event, member: User, players: list[Player]
) -> None:
    match = _record(trial_event, players, user=member)
    dispute_match(match, actor=players[0].account)
    with pytest.raises(MatchStateError):
        edit_match(
            match,
            actor=member,
            format=MatchFormat.DOUBLES,
            team_a=players[:2],
            team_b=players[2:],
            games=((11, 1), (11, 2)),
            played_on=WORKFLOW_PLAYED_ON,
        )


# Expiry


@override_settings(MATCH_CONFIRMATION_EXPIRY_DAYS=10)
def test_a_pending_trial_match_expires(
    trial_event: Event, member: User, players: list[Player]
) -> None:
    match = _record(trial_event, players, user=member)
    assert expire_unconfirmed_matches(now=timezone.now() + timedelta(days=11)) == 1
    match.refresh_from_db()
    assert match.status == MatchStatus.VOIDED


@override_settings(ORGANIZER_TRIAL_MATCHES=1)
def test_matches_recorded_after_the_trial_ends_count_at_once(
    trial_organizer: Organizer,
    trial_event: Event,
    member: User,
    players: list[Player],
) -> None:
    first = _record(trial_event, players, user=member)
    confirm_match(first, actor=players[0].account)
    confirm_match(first, actor=players[2].account)
    assert trial_organizer.verified_at is not None
    assert end_organizer_trials(now=trial_organizer.verified_at + timedelta(days=31))
    later = _record(
        trial_event, players, user=member, played_on=WORKFLOW_PLAYED_ON + timedelta(1)
    )
    assert later.status == MatchStatus.CONFIRMED
    assert not later.organizer_trial
