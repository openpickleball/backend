"""A moderator releases a trial Organizer's pending trial matches (#371).

Before launch few players will confirm, so a moderator may release a
trial Organizer's upload batch, or its trial matches recorded since a
date, as confirmed, with a reason. A moderator never releases a match
they played in (``moderates``), nor one of an Organizer they are a
member of. Made-up data only.
"""

from collections.abc import Callable
from datetime import date, timedelta
from typing import Any
from unittest import mock

import pytest
from django.contrib.contenttypes.models import ContentType
from django.utils import timezone

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs.models import Organizer
from apps.clubs.tests.factories import (
    OrganizerFactory,
    OrganizerMemberFactory,
    verified_organizer,
)
from apps.events.models import Event
from apps.events.tests.factories import EventFactory
from apps.matches.models import Match, MatchFormat, MatchStatus, SubmissionBatch
from apps.matches.permissions import MatchActionDenied
from apps.matches.services import record_match
from apps.matches.tests.conftest import WORKFLOW_GAMES, SignalLog
from apps.matches.workflow import (
    BulkReleaseResult,
    confirm_match,
    release_organizer_matches,
    release_submission_batch,
)
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

Capture = Callable[..., Any]
REASON = "Made-up release reason."


@pytest.fixture
def organizer() -> Organizer:
    return verified_organizer(trial=True)


@pytest.fixture
def trial_event(organizer: Organizer) -> Event:
    made: Event = EventFactory.create(organizer=organizer)
    return made


@pytest.fixture
def member(organizer: Organizer) -> User:
    account: User = UserFactory.create()
    OrganizerMemberFactory.create(organizer=organizer, account=account)
    return account


@pytest.fixture
def batch(trial_event: Event, member: User) -> SubmissionBatch:
    made: SubmissionBatch = SubmissionBatch.objects.create(
        submitted_by_user=member, event=trial_event
    )
    return made


def _record(
    event: Event,
    member: User,
    players: list[Player],
    *,
    day: int = 0,
    batch: SubmissionBatch | None = None,
) -> Match:
    return record_match(
        format=MatchFormat.DOUBLES,
        team_a=players[:2],
        team_b=players[2:],
        games=WORKFLOW_GAMES,
        played_on=date(2026, 2, 1) + timedelta(days=day),
        submitted_by_user=member,
        event=event,
        submission_batch=batch,
        sequence=day,
    ).match


def _four() -> list[Player]:
    return [PlayerFactory.create() for _ in range(4)]


def test_a_moderator_releases_a_trial_batch(
    trial_event: Event,
    member: User,
    batch: SubmissionBatch,
    moderator: User,
    signals: SignalLog,
    django_capture_on_commit_callbacks: Capture,
) -> None:
    players = _four()
    first = _record(trial_event, member, players, day=0, batch=batch)
    second = _record(trial_event, member, players, day=1, batch=batch)
    from apps.ratings.tasks import update_ratings_for_match

    with (
        mock.patch.object(update_ratings_for_match, "delay") as queued,
        django_capture_on_commit_callbacks(execute=True),
    ):
        result = release_submission_batch(batch, actor=moderator, reason=REASON)
    assert result == BulkReleaseResult(released=2, skipped=0, refused=0)
    for match in (first, second):
        match.refresh_from_db()
        assert match.status == MatchStatus.CONFIRMED
        assert Match.objects.counted().filter(pk=match.pk).exists()
        [event] = AuditEvent.objects.filter(
            action=AuditAction.MATCH_CONFIRM,
            target_content_type=ContentType.objects.get_for_model(Match),
            target_object_id=str(match.pk),
        )
        assert event.actor_user_id == moderator.pk
        assert event.reason == REASON
        assert event.after == {"status": "confirmed", "rule": "trial_release"}
        assert match.pk in signals.confirmed
    assert queued.call_count == 2
    [run] = AuditEvent.objects.filter(action=AuditAction.MATCH_BULK_RELEASE)
    assert run.actor_user_id == moderator.pk
    assert run.target_object_id == str(batch.pk)
    assert run.reason == REASON
    assert run.after == {
        "scope": "batch",
        "recorded_since": None,
        "released": 2,
        "skipped": 0,
        "refused": 0,
    }


def test_a_rerun_skips_what_is_no_longer_pending(
    trial_event: Event, member: User, batch: SubmissionBatch, moderator: User
) -> None:
    players = _four()
    _record(trial_event, member, players, day=0, batch=batch)
    release_submission_batch(batch, actor=moderator, reason=REASON)
    result = release_submission_batch(batch, actor=moderator, reason=REASON)
    assert result == BulkReleaseResult(released=0, skipped=1, refused=0)
    assert AuditEvent.objects.filter(action=AuditAction.MATCH_BULK_RELEASE).count() == 2


def test_a_moderator_releases_an_organizers_matches_since_a_date(
    organizer: Organizer,
    trial_event: Event,
    member: User,
    moderator: User,
) -> None:
    players = _four()
    match = _record(trial_event, member, players)
    today = timezone.now().date()
    later = release_organizer_matches(
        organizer,
        recorded_since=today + timedelta(days=1),
        actor=moderator,
        reason=REASON,
    )
    assert later == BulkReleaseResult(released=0, skipped=0, refused=0)
    result = release_organizer_matches(
        organizer, recorded_since=today, actor=moderator, reason=REASON
    )
    assert result == BulkReleaseResult(released=1, skipped=0, refused=0)
    match.refresh_from_db()
    assert match.status == MatchStatus.CONFIRMED
    run = (
        AuditEvent.objects.filter(action=AuditAction.MATCH_BULK_RELEASE)
        .order_by("pk")
        .last()
    )
    assert run is not None
    assert run.target_object_id == str(organizer.pk)
    assert run.after is not None
    assert run.after["scope"] == "organizer"
    assert run.after["recorded_since"] == today.isoformat()


def test_a_moderator_never_releases_a_match_they_played_in(
    trial_event: Event, member: User, batch: SubmissionBatch, moderator: User
) -> None:
    players = _four()
    played = PlayerFactory.create(account=moderator)
    mine = _record(trial_event, member, [played, *players[1:]], day=0, batch=batch)
    other = _record(trial_event, member, players, day=1, batch=batch)
    result = release_submission_batch(batch, actor=moderator, reason=REASON)
    assert result == BulkReleaseResult(released=1, skipped=0, refused=1)
    mine.refresh_from_db()
    other.refresh_from_db()
    assert mine.status == MatchStatus.PENDING
    assert other.status == MatchStatus.CONFIRMED


def test_a_moderator_who_is_a_member_releases_nothing(
    organizer: Organizer,
    trial_event: Event,
    member: User,
    batch: SubmissionBatch,
    moderator: User,
) -> None:
    OrganizerMemberFactory.create(organizer=organizer, account=moderator)
    match = _record(trial_event, member, _four(), batch=batch)
    result = release_submission_batch(batch, actor=moderator, reason=REASON)
    assert result == BulkReleaseResult(released=0, skipped=0, refused=1)
    match.refresh_from_db()
    assert match.status == MatchStatus.PENDING


def test_a_match_that_is_not_a_trial_match_is_never_released(
    moderator: User,
) -> None:
    organizer = verified_organizer()
    event = EventFactory.create(organizer=organizer)
    member = UserFactory.create()
    OrganizerMemberFactory.create(organizer=organizer, account=member)
    players = _four()
    pending = record_match(
        format=MatchFormat.DOUBLES,
        team_a=players[:2],
        team_b=players[2:],
        games=WORKFLOW_GAMES,
        played_on=date(2026, 2, 1),
        submitted_by_user=players[0].account,
    ).match
    _record(event, member, _four())
    result = release_organizer_matches(
        organizer,
        recorded_since=timezone.now().date(),
        actor=moderator,
        reason=REASON,
    )
    assert result == BulkReleaseResult(released=0, skipped=0, refused=0)
    pending.refresh_from_db()
    assert pending.status == MatchStatus.PENDING


def test_a_partly_confirmed_match_is_released(
    trial_event: Event, member: User, batch: SubmissionBatch, moderator: User
) -> None:
    players = _four()
    match = _record(trial_event, member, players, batch=batch)
    confirm_match(match, actor=players[0].account)
    release_submission_batch(batch, actor=moderator, reason=REASON)
    match.refresh_from_db()
    assert match.status == MatchStatus.CONFIRMED


@pytest.mark.parametrize("who", ["member", "player", "verifier"])
def test_a_non_moderator_is_refused_before_any_read(
    who: str, trial_event: Event, member: User, batch: SubmissionBatch
) -> None:
    players = _four()
    match = _record(trial_event, member, players, batch=batch)
    actor = {"member": member, "player": players[0].account}.get(who)
    if actor is None:
        actor = UserFactory.create()
    with (
        mock.patch.object(Match.objects, "filter") as read,
        pytest.raises(MatchActionDenied),
    ):
        release_submission_batch(batch, actor=actor, reason=REASON)
    read.assert_not_called()
    with pytest.raises(MatchActionDenied):
        release_organizer_matches(
            trial_event.organizer,
            recorded_since=date(2026, 1, 1),
            actor=actor,
            reason=REASON,
        )
    match.refresh_from_db()
    assert match.status == MatchStatus.PENDING


@pytest.mark.parametrize("reason", ["", "   "])
def test_a_blank_reason_is_refused(
    reason: str, batch: SubmissionBatch, organizer: Organizer, moderator: User
) -> None:
    with pytest.raises(ValueError, match="reason"):
        release_submission_batch(batch, actor=moderator, reason=reason)
    with pytest.raises(ValueError, match="reason"):
        release_organizer_matches(
            organizer, recorded_since=date(2026, 1, 1), actor=moderator, reason=reason
        )
    assert not AuditEvent.objects.filter(action=AuditAction.MATCH_BULK_RELEASE).exists()


def test_an_unsaved_batch_or_organizer_is_refused(moderator: User) -> None:
    with pytest.raises(ValueError, match="Save"):
        release_submission_batch(SubmissionBatch(), actor=moderator, reason=REASON)
    with pytest.raises(ValueError, match="Save"):
        release_organizer_matches(
            OrganizerFactory.build(),
            recorded_since=date(2026, 1, 1),
            actor=moderator,
            reason=REASON,
        )
