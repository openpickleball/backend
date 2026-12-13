"""The end of a Partner Application's trial (#557, ADR 0128).

A direct submission approval starts a trial. The daily task ends it only
once enough trial matches of the current approval are confirmed, enough
days have passed since it, and none of the application's direct matches
is disputed or held by an open possible duplicate flag. A suspension
keeps the trial; a withdrawn approval that is given again starts a new
one. Made-up data only.
"""

from datetime import date, datetime, timedelta
from typing import Any
from unittest import mock

import pytest
from django.contrib.auth.models import Group
from django.db import DatabaseError
from django.utils import timezone

from apps.accounts.models import User
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs.tests.factories import verified_organizer
from apps.events.tests.factories import EventFactory
from apps.matches.models import Match, MatchFormat, MatchStatus, MatchType
from apps.matches.permissions import MODERATOR_GROUP
from apps.matches.services import record_match
from apps.matches.tests.factories import direct_application, void_for_test
from apps.matches.workflow import (
    MatchStateError,
    confirm_match,
    dispute_match,
    edit_match,
    release_application_matches,
)
from apps.partners import tasks, trials
from apps.partners.approval import (
    approve_direct,
    set_scope_set,
    suspend_application,
    unsuspend_application,
    withdraw_direct,
)
from apps.partners.models import PartnerApplication
from apps.partners.scopes import ScopeSet
from apps.partners.tests.factories import (
    OrganizerApplicationGrantFactory,
    approve,
    reviewable_application,
    reviewer,
)
from apps.partners.trials import (
    TrialEndFailed,
    end_direct_trials,
    trial_complete,
    trial_progress,
)
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

DAYS = 30
REASON = "Made-up review reason."
FIRST_DAY = date(2026, 1, 1)


@pytest.fixture(autouse=True)
def two_matches(settings: Any) -> None:
    settings.PARTNER_TRIAL_MATCHES = 2
    settings.PARTNER_TRIAL_DAYS = DAYS


@pytest.fixture
def application() -> PartnerApplication:
    return direct_application()


@pytest.fixture
def moderator() -> User:
    account: User = reviewer()
    account.groups.add(Group.objects.get(name=MODERATOR_GROUP))
    return account


@pytest.fixture
def players() -> list[Player]:
    return [PlayerFactory.create() for _ in range(4)]


def _teams(players: list[Player], day: int) -> dict[str, Any]:
    return {
        "format": MatchFormat.DOUBLES,
        "team_a": players[:2],
        "team_b": players[2:],
        "played_on": FIRST_DAY + timedelta(days=day),
    }


def _record(application: PartnerApplication, players: list[Player], day: int) -> Match:
    return record_match(
        **_teams(players, day),
        games=((11, 7), (11, 9)),
        submitted_by_application=application,
        match_type=MatchType.LEAGUE,
    ).match


def _record_new(application: PartnerApplication, players: list[Player]) -> Match:
    """Another match of the same teams: another date and other scores, so
    it repeats no match of the trial (#558)."""
    return record_match(
        **_teams(players, 9),
        games=((11, 2), (11, 3)),
        submitted_by_application=application,
        match_type=MatchType.LEAGUE,
    ).match


def _confirm(match: Match, players: list[Player]) -> None:
    confirm_match(match, actor=players[0].account)
    confirm_match(match, actor=players[2].account)


def _two_confirmed(
    application: PartnerApplication, players: list[Player], first: int = 0
) -> list[Match]:
    matches = [_record(application, players, first + day) for day in range(2)]
    for match in matches:
        _confirm(match, players)
    return matches


def _due(application: PartnerApplication) -> datetime:
    """The first moment the trial has lasted its days."""
    assert application.direct_approved_at is not None
    return application.direct_approved_at + timedelta(days=DAYS)


def _in_trial(application: PartnerApplication) -> bool:
    return PartnerApplication.objects.get(pk=application.pk).in_direct_trial


def _ends() -> list[AuditEvent]:
    return list(
        AuditEvent.objects.filter(action=AuditAction.OAUTH_APP_DIRECT_TRIAL_END)
    )


def test_the_trial_ends_at_the_exact_count_and_day(
    application: PartnerApplication, players: list[Player]
) -> None:
    _two_confirmed(application, players)
    now = _due(application)

    assert end_direct_trials(now=now) == 1

    application.refresh_from_db()
    assert application.direct_trial_ended_at == now
    assert not application.in_direct_trial
    [event] = _ends()
    assert event.actor_user is None
    assert event.actor_application is None
    assert event.target_object_id == str(application.pk)
    assert event.before == {"direct_trial_ended_at": None}
    assert event.after is not None
    assert event.after.pop("direct_trial_ended_at")
    assert event.after == {"confirmed_matches": 2, "trial_days": DAYS}
    # Running again changes nothing.
    assert end_direct_trials(now=now) == 0
    assert len(_ends()) == 1


def test_a_match_recorded_after_the_end_is_confirmed(
    application: PartnerApplication, players: list[Player]
) -> None:
    _two_confirmed(application, players)
    end_direct_trials(now=_due(application))

    assert _record_new(application, players).status == MatchStatus.CONFIRMED


def test_one_moment_too_early_keeps_the_trial(
    application: PartnerApplication, players: list[Player]
) -> None:
    _two_confirmed(application, players)

    assert end_direct_trials(now=_due(application) - timedelta(microseconds=1)) == 0
    assert _in_trial(application)
    assert _ends() == []


def test_one_confirmed_match_too_few_keeps_the_trial(
    application: PartnerApplication, players: list[Player]
) -> None:
    _confirm(_record(application, players, 0), players)
    # One team only: still pending.
    confirm_match(_record(application, players, 1), actor=players[0].account)

    assert end_direct_trials(now=_due(application)) == 0
    assert _in_trial(application)


def test_a_voided_match_no_longer_counts(
    application: PartnerApplication, players: list[Player]
) -> None:
    first, _second = _two_confirmed(application, players)
    void_for_test(first)

    assert end_direct_trials(now=_due(application)) == 0


def test_a_correction_refused_in_the_trial_changes_no_count(
    application: PartnerApplication, players: list[Player]
) -> None:
    """The application corrects nothing in its trial (#558)."""
    first, _second = _two_confirmed(application, players)

    with pytest.raises(MatchStateError):
        edit_match(
            first, actor=application, **_teams(players, 0), games=((11, 2), (11, 3))
        )

    assert trial_progress(application).confirmed_matches == 2
    assert end_direct_trials(now=_due(application)) == 1


def test_only_this_applications_direct_trial_matches_count(
    application: PartnerApplication, players: list[Player]
) -> None:
    """Not another application's, and not its Event matches."""
    _confirm(_record(application, players, 0), players)
    _confirm(_record(direct_application(), players, 1), players)
    organizer = verified_organizer()
    OrganizerApplicationGrantFactory.create(
        organizer=organizer, application=application
    )
    event = EventFactory.create(organizer=organizer)
    record_match(
        **_teams(players, 2),
        games=((11, 7), (11, 9)),
        submitted_by_application=application,
        event=event,
    )

    assert trial_progress(application).confirmed_matches == 1
    assert end_direct_trials(now=_due(application)) == 0


def test_a_disputed_direct_match_keeps_the_trial(
    application: PartnerApplication, players: list[Player]
) -> None:
    _two_confirmed(application, players)
    disputed = _record(application, players, 5)
    dispute_match(disputed, actor=players[0].account)

    assert end_direct_trials(now=_due(application)) == 0
    assert _in_trial(application)


def test_another_applications_dispute_does_not_matter(
    application: PartnerApplication, players: list[Player]
) -> None:
    _two_confirmed(application, players)
    disputed = _record(direct_application(), players, 5)
    dispute_match(disputed, actor=players[0].account)

    assert end_direct_trials(now=_due(application)) == 1


@pytest.mark.parametrize("earlier", [True, False])
def test_an_open_duplicate_hold_on_either_side_keeps_the_trial(
    earlier: bool, application: PartnerApplication, players: list[Player]
) -> None:
    """A near duplicate (same teams and date, other scores) from a player,
    before or after the application's match, until one side is voided."""
    two = _two_confirmed(application, players) if earlier else []
    near = record_match(
        **_teams(players, 0),
        games=((11, 5), (11, 3)),
        submitted_by_user=players[0].account,
    ).match
    if not two:
        _two_confirmed(application, players)

    assert end_direct_trials(now=_due(application)) == 0
    assert _in_trial(application)

    void_for_test(near)
    assert end_direct_trials(now=_due(application)) == 1


def test_a_released_match_counts(
    application: PartnerApplication, players: list[Player], moderator: User
) -> None:
    for day in range(2):
        _record(application, players, day)
    release_application_matches(
        application,
        recorded_since=timezone.now().date(),
        actor=moderator,
        reason=REASON,
    )

    assert end_direct_trials(now=_due(application)) == 1


# Approval changes


@pytest.fixture
def reviewed() -> PartnerApplication:
    application = approve(reviewable_application(ScopeSet.SUBMITTER))
    for _ in range(2):
        approve_direct(application, actor=reviewer(), reason=REASON)
    application.refresh_from_db()
    return application


def test_a_suspended_application_is_ended_only_once_unsuspended(
    reviewed: PartnerApplication, players: list[Player]
) -> None:
    """Its days still pass meanwhile."""
    _two_confirmed(reviewed, players)
    suspend_application(reviewed, actor=reviewer(), reason=REASON)
    assert end_direct_trials(now=_due(reviewed)) == 0
    assert _in_trial(reviewed)

    unsuspend_application(reviewed, actor=reviewer(), reason=REASON)
    assert end_direct_trials(now=_due(reviewed)) == 1


def test_an_ended_trial_stays_ended_through_a_suspension(
    reviewed: PartnerApplication, players: list[Player]
) -> None:
    _two_confirmed(reviewed, players)
    end_direct_trials(now=_due(reviewed))
    suspend_application(reviewed, actor=reviewer(), reason=REASON)
    unsuspend_application(reviewed, actor=reviewer(), reason=REASON)

    reviewed.refresh_from_db()
    assert _record_new(reviewed, players).status == MatchStatus.CONFIRMED


@pytest.mark.parametrize("how", ["withdrawn", "narrowed"])
def test_a_new_approval_starts_over(
    how: str, reviewed: PartnerApplication, players: list[Player], moderator: User
) -> None:
    """The old trial's matches do not count toward the new one, but a
    moderator may still release those left pending."""
    _two_confirmed(reviewed, players)
    pending = _record(reviewed, players, 4)
    if how == "withdrawn":
        withdraw_direct(reviewed, actor=reviewer(), reason=REASON)
    else:
        set_scope_set(
            reviewed, scope_set=ScopeSet.READ_ONLY, actor=reviewer(), reason=REASON
        )
        # Widened again, as a new production approval does.
        approve(reviewed, ScopeSet.SUBMITTER)
    assert end_direct_trials(now=timezone.now() + timedelta(days=400)) == 0
    for _ in range(2):
        approve_direct(reviewed, actor=reviewer(), reason=REASON)
    reviewed.refresh_from_db()

    assert trial_progress(reviewed).confirmed_matches == 0
    assert end_direct_trials(now=_due(reviewed)) == 0
    result = release_application_matches(
        reviewed,
        recorded_since=timezone.now().date(),
        actor=moderator,
        reason=REASON,
    )
    assert result.released == 1
    pending.refresh_from_db()
    assert pending.status == MatchStatus.CONFIRMED
    assert trial_progress(reviewed).confirmed_matches == 0

    _two_confirmed(reviewed, players, first=10)
    assert end_direct_trials(now=_due(reviewed)) == 1


def test_the_end_checks_the_approval_again_under_the_lock(
    application: PartnerApplication, players: list[Player]
) -> None:
    """A trial judged on an approval that has changed since is not ended."""
    _two_confirmed(application, players)
    now = _due(application)
    stale = PartnerApplication.objects.get(pk=application.pk)
    application.direct_approved_at = _due(application) - timedelta(days=DAYS, hours=1)
    application.save(update_fields=["direct_approved_at"])

    assert trials._end_one(stale, now) is False
    assert _in_trial(application)


# Running


def test_one_failure_never_stops_the_others(
    players: list[Player], caplog: pytest.LogCaptureFixture
) -> None:
    applications = [direct_application(name="Zanzibarro Quillfeather")]
    applications.append(direct_application())
    for number, application in enumerate(applications):
        _two_confirmed(application, players, first=10 * number)
    real = trials._end_one

    def fail_first(candidate: PartnerApplication, now: datetime) -> bool:
        if candidate.pk == applications[0].pk:
            raise DatabaseError("made-up quoted value")
        return real(candidate, now)

    with (
        mock.patch.object(trials, "_end_one", side_effect=fail_first),
        pytest.raises(TrialEndFailed, match="1 application trials") as raised,
    ):
        end_direct_trials(now=_due(applications[1]))

    assert raised.value.failed == 1
    assert _in_trial(applications[0])
    assert not _in_trial(applications[1])
    assert "made-up quoted value" not in caplog.text
    assert "Zanzibarro" not in caplog.text
    assert applications[0].client_id not in caplog.text


def test_the_task_ends_trials(
    application: PartnerApplication, players: list[Player]
) -> None:
    # Approved long ago: an earlier approval keeps every match in it.
    application.direct_approved_at = timezone.now() - timedelta(days=DAYS + 1)
    application.save(update_fields=["direct_approved_at"])
    _two_confirmed(application, players)

    assert tasks.end_direct_trials() == 1
    assert not _in_trial(application)


def test_beat_runs_the_task_daily(settings: Any) -> None:
    entry = settings.CELERY_BEAT_SCHEDULE["end-direct-trials"]

    assert entry["task"] == tasks.end_direct_trials.name
    assert entry["options"] == {"expire_seconds": 3600}
    others = [
        other["schedule"]
        for name, other in settings.CELERY_BEAT_SCHEDULE.items()
        if name != "end-direct-trials"
    ]
    assert entry["schedule"] not in others


# Progress


def test_progress_in_the_trial(
    application: PartnerApplication, players: list[Player]
) -> None:
    _confirm(_record(application, players, 0), players)
    _record(application, players, 1)

    progress = trial_progress(application)

    assert progress.in_trial
    assert progress.confirmed_matches == 1
    assert progress.matches_required == 2
    assert progress.earliest_end == _due(application)


def test_progress_out_of_a_trial() -> None:
    for application in (
        direct_application(trial=False),
        approve(reviewable_application(ScopeSet.SUBMITTER)),
    ):
        progress = trial_progress(application)
        assert not progress.in_trial
        assert progress.confirmed_matches == 0
        assert progress.earliest_end is None
        assert not trial_complete(application, now=timezone.now() + timedelta(days=400))
