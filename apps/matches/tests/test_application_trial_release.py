"""A moderator releases an application's pending trial matches (#557,
ADR 0128), by batch or all recorded since a date.

The rules are the Organizer trial's (#371): a moderator, a reason, one
transaction and one Audit Event per match, and never a match the
moderator played in, submitted, or whose application they own or whose
owning Organizer they belong to. While the application has no direct
authority, none of its matches is released. Made-up data only.
"""

from collections.abc import Callable
from datetime import date, timedelta
from typing import Any
from unittest import mock

import pytest
from django.contrib.contenttypes.models import ContentType
from django.core import mail
from django.utils import timezone

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs.tests.factories import OrganizerMemberFactory, verified_organizer
from apps.matches import notices
from apps.matches.models import (
    Match,
    MatchFormat,
    MatchStatus,
    MatchType,
    SubmissionBatch,
)
from apps.matches.permissions import MatchActionDenied
from apps.matches.services import record_match
from apps.matches.tests.conftest import WORKFLOW_GAMES, SignalLog
from apps.matches.tests.factories import direct_application, end_direct_trial_for_test
from apps.matches.workflow import (
    BulkReleaseResult,
    confirm_match,
    dispute_match,
    release_application_matches,
    release_submission_batch,
)
from apps.partners.models import PartnerApplication
from apps.partners.scopes import ScopeSet
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

Capture = Callable[..., Any]
REASON = "Made-up release reason."
RECORDED = "A match you played in was recorded on OPEN"


@pytest.fixture
def application() -> PartnerApplication:
    return direct_application()


@pytest.fixture
def players() -> list[Player]:
    return [PlayerFactory.create() for _ in range(4)]


@pytest.fixture
def batch(application: PartnerApplication) -> SubmissionBatch:
    return SubmissionBatch.objects.create(submitted_by_application=application)


def _record(
    application: PartnerApplication,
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
        submitted_by_application=application,
        match_type=MatchType.LEAGUE,
        submission_batch=batch,
        sequence=day,
    ).match


def _release(
    application: PartnerApplication, moderator: User, since: date | None = None
) -> BulkReleaseResult:
    return release_application_matches(
        application,
        recorded_since=since or timezone.now().date(),
        actor=moderator,
        reason=REASON,
    )


def _status(match: Match) -> str:
    return Match.objects.get(pk=match.pk).status


def _confirm_events(match: Match) -> list[AuditEvent]:
    return list(
        AuditEvent.objects.filter(
            action=AuditAction.MATCH_CONFIRM,
            target_content_type=ContentType.objects.get_for_model(Match),
            target_object_id=str(match.pk),
        )
    )


def test_a_moderator_releases_an_applications_matches_since_a_date(
    application: PartnerApplication,
    players: list[Player],
    moderator: User,
    signals: SignalLog,
) -> None:
    match = _record(application, players)
    today = timezone.now().date()

    later = _release(application, moderator, today + timedelta(days=1))
    assert later == BulkReleaseResult(released=0, skipped=0, refused=0)
    result = _release(application, moderator, today)

    assert result == BulkReleaseResult(released=1, skipped=0, refused=0)
    assert Match.objects.counted().filter(pk=match.pk).exists()
    assert match.pk in signals.confirmed
    [event] = _confirm_events(match)
    assert event.actor_user_id == moderator.pk
    assert event.reason == REASON
    assert event.after == {"status": "confirmed", "rule": "trial_release"}
    run = AuditEvent.objects.filter(action=AuditAction.MATCH_BULK_RELEASE).latest("pk")
    assert run.actor_user_id == moderator.pk
    assert run.target_object_id == str(application.pk)
    assert run.reason == REASON
    assert run.after == {
        "scope": "application",
        "recorded_since": today.isoformat(),
        "released": 1,
        "skipped": 0,
        "refused": 0,
    }


def test_a_moderator_releases_an_applications_trial_batch(
    application: PartnerApplication,
    players: list[Player],
    batch: SubmissionBatch,
    moderator: User,
) -> None:
    matches = [_record(application, players, day=day, batch=batch) for day in range(2)]
    outside = _record(application, players, day=5)

    result = release_submission_batch(batch, actor=moderator, reason=REASON)

    assert result == BulkReleaseResult(released=2, skipped=0, refused=0)
    assert {_status(match) for match in matches} == {MatchStatus.CONFIRMED}
    assert _status(outside) == MatchStatus.PENDING


def test_only_this_applications_trial_matches_are_found(
    application: PartnerApplication, players: list[Player], moderator: User
) -> None:
    others = _record(direct_application(), players, day=1)
    trusted = direct_application(trial=False)
    _record(trusted, players, day=2)

    nothing = BulkReleaseResult(released=0, skipped=0, refused=0)
    assert _release(application, moderator) == nothing
    assert _release(trusted, moderator) == nothing
    assert _status(others) == MatchStatus.PENDING


def test_a_match_no_longer_pending_is_skipped(
    application: PartnerApplication, players: list[Player], moderator: User
) -> None:
    confirmed = _record(application, players, day=0)
    for player in (players[0], players[2]):
        confirm_match(confirmed, actor=player.account)
    disputed = _record(application, players, day=1)
    dispute_match(disputed, actor=players[0].account)

    result = _release(application, moderator)

    assert result == BulkReleaseResult(released=0, skipped=2, refused=0)
    assert _status(disputed) == MatchStatus.DISPUTED


def test_matches_of_an_ended_trial_stay_releasable(
    application: PartnerApplication, players: list[Player], moderator: User
) -> None:
    match = _record(application, players)
    end_direct_trial_for_test(application)

    assert _release(application, moderator).released == 1
    assert _status(match) == MatchStatus.CONFIRMED


def test_a_moderator_never_releases_a_match_they_played_in(
    application: PartnerApplication, players: list[Player], moderator: User
) -> None:
    mine = PlayerFactory.create(account=moderator)
    played = _record(application, [mine, *players[1:]], day=0)
    other = _record(application, players, day=1)

    result = _release(application, moderator)

    assert result == BulkReleaseResult(released=1, skipped=0, refused=1)
    assert _status(played) == MatchStatus.PENDING
    assert _status(other) == MatchStatus.CONFIRMED


def test_the_applications_owner_releases_nothing(
    players: list[Player], moderator: User
) -> None:
    application = direct_application(user=moderator)
    match = _record(application, players)

    assert _release(application, moderator).refused == 1
    assert _status(match) == MatchStatus.PENDING


def test_a_member_of_the_owning_organizer_releases_nothing(
    players: list[Player], moderator: User
) -> None:
    organizer = verified_organizer()
    application = direct_application(organizer=organizer)
    OrganizerMemberFactory.create(organizer=organizer, account=moderator)
    match = _record(application, players)

    assert _release(application, moderator).refused == 1
    assert _status(match) == MatchStatus.PENDING


@pytest.mark.parametrize(
    "lost",
    [
        {"suspended_at": "now"},
        {"scope_set": ScopeSet.READ_ONLY},
        {
            "direct_approved_at": None,
            "direct_approved_by": None,
            "direct_trial_ended_at": None,
        },
    ],
    ids=["suspended", "narrowed", "withdrawn"],
)
def test_nothing_is_released_without_direct_authority(
    lost: dict[str, Any],
    application: PartnerApplication,
    players: list[Player],
    batch: SubmissionBatch,
    moderator: User,
) -> None:
    match = _record(application, players, batch=batch)
    values = {k: timezone.now() if v == "now" else v for k, v in lost.items()}
    PartnerApplication.objects.filter(pk=application.pk).update(**values)

    refused = BulkReleaseResult(released=0, skipped=0, refused=1)
    assert _release(application, moderator) == refused
    assert release_submission_batch(batch, actor=moderator, reason=REASON) == refused
    assert _status(match) == MatchStatus.PENDING
    assert _confirm_events(match) == []


def test_a_release_tells_each_player_once(
    application: PartnerApplication,
    players: list[Player],
    batch: SubmissionBatch,
    moderator: User,
    django_capture_on_commit_callbacks: Capture,
) -> None:
    """One recorded notice each, for a single match and for a batch, also
    when the batch's own notices run afterwards."""
    _record(application, players, day=0)
    others = [PlayerFactory.create() for _ in range(4)]
    _record(application, others, day=1, batch=batch)

    with django_capture_on_commit_callbacks(execute=True):
        assert _release(application, moderator).released == 2
    notices.send_batch_notices(batch.pk)

    told = sorted((m.to[0], m.subject) for m in mail.outbox)
    assert told == sorted((p.account.email, RECORDED) for p in [*players, *others])


def test_anyone_but_a_moderator_is_refused_before_any_read(
    application: PartnerApplication, players: list[Player]
) -> None:
    match = _record(application, players)
    owner = application.user
    assert owner is not None
    for actor in (owner, players[0].account, UserFactory.create()):
        with (
            mock.patch.object(Match.objects, "filter") as read,
            pytest.raises(MatchActionDenied),
        ):
            _release(application, actor)
        read.assert_not_called()
    assert _status(match) == MatchStatus.PENDING


def test_a_blank_reason_and_an_unsaved_application_are_refused(
    application: PartnerApplication, moderator: User
) -> None:
    today = timezone.now().date()
    with pytest.raises(ValueError, match="reason"):
        release_application_matches(
            application, recorded_since=today, actor=moderator, reason=" "
        )
    with pytest.raises(ValueError, match="Save"):
        _release(PartnerApplication(), moderator)
    assert not AuditEvent.objects.filter(action=AuditAction.MATCH_BULK_RELEASE).exists()
