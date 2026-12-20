"""Direct matches: an app with direct authority records a match with no
Event (issue #555, ADR 0128).

These tests cover the model, the check constraint, the permission
rules, and the services and workflow: the match type rules, pending
creation, duplicates, holds, disputes, corrections, voids, unusual
flags, and notices. A direct match has no Event and an application submitter, and
stores the app's label (``tournament``, ``league``, or ``rec_verified``).
Only an application with direct authority (``has_direct_authority``)
submits, changes, or voids one. ``test_direct_club_matches`` covers the
ones that name a Club (#556).
Made-up data only.
"""

from collections.abc import Callable
from datetime import date
from typing import Any
from unittest import mock

import pytest
from django.contrib.auth.models import AnonymousUser
from django.contrib.contenttypes.models import ContentType
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs.models import Club
from apps.clubs.tests.factories import (
    ClubFactory,
    OrganizerMemberFactory,
    verified_organizer,
)
from apps.events.models import Event
from apps.events.tests.factories import EventFactory
from apps.matches import services, workflow
from apps.matches.emails import render_dispute_notice
from apps.matches.models import (
    DIRECT_MATCH_TYPES,
    DirectMatchType,
    FlagReason,
    FlagRule,
    Match,
    MatchFlag,
    MatchFormat,
    MatchStatus,
    MatchType,
    direct_match_q,
)
from apps.matches.permissions import (
    MatchActionDenied,
    MatchPermissionDenied,
    MatchSubmission,
    VouchLevel,
    can_change_match,
    can_confirm_as_organizer,
    can_correct_as_player,
    can_create_match,
    can_submit_direct,
    can_void_match,
    corrects_as_player,
    has_direct_authority,
    partner_readable,
    settles_dispute,
    vouch_level,
)
from apps.matches.services import (
    DuplicateKind,
    DuplicateMatchError,
    MatchValidationError,
    check_match_submission,
    record_match,
)
from apps.matches.tests.conftest import WORKFLOW_GAMES, WORKFLOW_PLAYED_ON, SignalLog
from apps.matches.tests.factories import (
    DoublesMatchFactory,
    MatchFactory,
    direct_application,
    end_direct_trial_for_test,
    grant_direct_authority,
    mark_confirmed,
)
from apps.matches.workflow import (
    MatchStateError,
    _flag_vouched,
    _unvouched_by_team,
    confirm_match,
    dispute_match,
    edit_match,
    void_match,
    vouch_for_match,
    vouchable_holds,
    withdraw_dispute,
)
from apps.partners.approval import approve_direct
from apps.partners.models import PartnerApplication
from apps.partners.scopes import ScopeSet
from apps.partners.tests.factories import (
    PartnerApplicationFactory,
    approve,
    approved_application,
    reviewable_application,
    reviewer,
)
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

PLAYED_ON = date(2026, 6, 1)


def _write(application: PartnerApplication, **values: Any) -> PartnerApplication:
    for name, value in values.items():
        setattr(application, name, value)
    application.save(update_fields=list(values))
    return application


def _players() -> list[Player]:
    return [PlayerFactory.create(), PlayerFactory.create()]


def _submission(players: list[Player], club: Club | None = None) -> MatchSubmission:
    return MatchSubmission(
        event=None, club=club, player_ids=frozenset(p.pk for p in players)
    )


def _direct_match(application: PartnerApplication, **kwargs: Any) -> Match:
    made: Match = MatchFactory.create(
        direct=True, submitted_by_application=application, **kwargs
    )
    return made


# Applications without direct authority, each built from scratch.


def _no_direct() -> PartnerApplication:
    return approved_application(ScopeSet.SUBMITTER)


def _pending_first() -> PartnerApplication:
    return _write(
        approved_application(ScopeSet.SUBMITTER),
        direct_first_approved_at=timezone.now(),
        direct_first_approved_by=UserFactory.create(),
    )


def _read_only() -> PartnerApplication:
    return _write(direct_application(), scope_set=ScopeSet.READ_ONLY)


def _suspended() -> PartnerApplication:
    return _write(direct_application(), suspended_at=timezone.now())


def _revoked() -> PartnerApplication:
    return _write(
        direct_application(),
        revoked_at=timezone.now(),
        approved_at=None,
        approved_by=None,
        scope_set=ScopeSet.NONE,
    )


def _sandbox() -> PartnerApplication:
    return _write(direct_application(), is_sandbox=True)


def _unapproved() -> PartnerApplication:
    return PartnerApplicationFactory.create()


WITHOUT_AUTHORITY: dict[str, Callable[[], PartnerApplication]] = {
    "no_direct_approval": _no_direct,
    "pending_first_approval": _pending_first,
    "read_only_scope_set": _read_only,
    "suspended": _suspended,
    "revoked": _revoked,
    "sandbox_row": _sandbox,
    "unapproved": _unapproved,
}


@pytest.fixture
def direct() -> PartnerApplication:
    return direct_application()


# The model and the check constraint (criterion 6).


def test_the_direct_types_are_the_trusted_match_types() -> None:
    assert DirectMatchType.values == [
        MatchType.TOURNAMENT,
        MatchType.LEAGUE,
        MatchType.REC_VERIFIED,
    ]
    assert set(DIRECT_MATCH_TYPES) == set(DirectMatchType.values)
    assert MatchType.SELF_REPORTED not in DIRECT_MATCH_TYPES
    for choice in DirectMatchType:
        assert MatchType(choice.value).label == choice.label


def test_direct_match_q_is_no_event_and_an_application() -> None:
    application = approved_application()
    direct_made = _direct_match(application)
    by_user = MatchFactory.create()
    event_match = MatchFactory.create(
        by_application=True,
        submitted_by_application=application,
        event=EventFactory.create(),
    )

    found = set(Match.objects.filter(direct_match_q()).values_list("pk", flat=True))

    assert direct_made.pk in found
    assert by_user.pk not in found
    assert event_match.pk not in found


def test_the_direct_trait_builds_a_direct_match() -> None:
    match: Match = MatchFactory.create(direct=True)

    assert match.event_id is None
    assert match.club_id is None
    assert match.submitted_by_user_id is None
    assert match.submitted_by_application_id is not None
    assert match.external_id
    assert match.match_type == MatchType.TOURNAMENT


@pytest.mark.parametrize("match_type", DirectMatchType.values)
@pytest.mark.parametrize("with_club", [False, True])
def test_the_database_accepts_a_direct_match_of_each_type(
    match_type: str, with_club: bool
) -> None:
    club = ClubFactory.create() if with_club else None
    match: Match = MatchFactory.create(direct=True, match_type=match_type, club=club)

    match.refresh_from_db()
    assert match.match_type == match_type
    match.full_clean(exclude=["public_code"])


def _self_reported_app_values(**overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "format": MatchFormat.SINGLES,
        "played_on": PLAYED_ON,
        "best_of": 1,
        "submitted_by_application": PartnerApplicationFactory.create(),
        "external_id": "made-up-direct-1",
        "match_type": MatchType.SELF_REPORTED,
    }
    values.update(overrides)
    return values


def test_the_database_refuses_a_self_reported_direct_match_with_a_club() -> None:
    values = _self_reported_app_values(club=ClubFactory.create())
    with (
        transaction.atomic(),
        pytest.raises(IntegrityError, match="matches_match_match_type_fits_source"),
    ):
        Match.objects.create(**values)


def test_the_database_accepts_a_self_reported_app_match_with_no_club() -> None:
    # The old alternative still passes it (the by_application factory
    # relies on it); the service refuses it, not the database.
    made = Match.objects.create(**_self_reported_app_values())

    assert Match.objects.filter(
        pk=made.pk, club__isnull=True, match_type=MatchType.SELF_REPORTED
    ).exists()


@pytest.mark.parametrize("match_type", DirectMatchType.values)
def test_an_account_match_with_no_event_still_needs_its_old_type(
    match_type: str,
) -> None:
    values: dict[str, Any] = {
        "format": MatchFormat.SINGLES,
        "played_on": PLAYED_ON,
        "best_of": 1,
        "submitted_by_user": UserFactory.create(),
        "match_type": match_type,
    }
    with (
        transaction.atomic(),
        pytest.raises(IntegrityError, match="matches_match_match_type_fits_source"),
    ):
        Match.objects.create(**values)


def test_clean_accepts_a_direct_match_and_refuses_an_account_one() -> None:
    direct_made = Match(
        format=MatchFormat.SINGLES,
        played_on=PLAYED_ON,
        best_of=1,
        submitted_by_application=PartnerApplicationFactory.create(),
        external_id="made-up-direct-2",
        match_type=MatchType.LEAGUE,
    )
    direct_made.full_clean(exclude=["public_code"])

    by_account = Match(
        format=MatchFormat.SINGLES,
        played_on=PLAYED_ON,
        best_of=1,
        submitted_by_user=UserFactory.create(),
        match_type=MatchType.LEAGUE,
    )
    assert by_account._match_type_fits() is False


def test_old_rows_still_pass() -> None:
    application = approved_application()
    MatchFactory.create()
    MatchFactory.create(club=ClubFactory.create())
    MatchFactory.create(event=EventFactory.create())
    MatchFactory.create(by_application=True, submitted_by_application=application)
    MatchFactory.create(
        by_application=True,
        submitted_by_application=application,
        club=ClubFactory.create(),
    )

    for match in Match.objects.all():
        match.full_clean(exclude=["public_code"])


# Criterion 1: can_create_match with no Event.


def test_an_application_with_direct_authority_may_create_a_direct_match(
    direct: PartnerApplication,
) -> None:
    assert has_direct_authority(direct)
    assert can_create_match(direct, _submission(_players()))


@pytest.mark.parametrize("make", WITHOUT_AUTHORITY.values(), ids=WITHOUT_AUTHORITY)
def test_an_application_without_direct_authority_may_not(
    make: Callable[[], PartnerApplication], settings: Any
) -> None:
    settings.OPEN_SANDBOX = False
    application = make()

    assert not has_direct_authority(application)
    assert not can_create_match(application, _submission(_players()))


def test_a_sandbox_row_has_it_only_in_a_sandbox(settings: Any) -> None:
    application = _sandbox()

    settings.OPEN_SANDBOX = True
    assert can_create_match(application, _submission(_players()))


def test_a_direct_match_with_an_ungranted_club_is_refused_for_every_actor(
    direct: PartnerApplication,
) -> None:
    players = _players()
    club = ClubFactory.create()

    assert not can_create_match(direct, _submission(players, club))
    assert not can_create_match(players[0].account, _submission(players, club))


def test_an_account_keeps_the_self_submission_rule(direct: PartnerApplication) -> None:
    players = _players()
    outsider = UserFactory.create()

    assert can_create_match(players[0].account, _submission(players))
    assert not can_create_match(outsider, _submission(players))
    assert not can_create_match(AnonymousUser(), _submission(players))


def test_an_unsaved_application_is_refused() -> None:
    unsaved = PartnerApplication(name="Made-up App")

    assert not can_create_match(unsaved, _submission(_players()))


# Criterion 2: can_submit_direct.


def test_can_submit_direct_needs_authority_and_no_ungranted_club(
    direct: PartnerApplication,
) -> None:
    assert can_submit_direct(direct, club=None) is True
    ungranted = ClubFactory.create().public_code
    assert can_submit_direct(direct, club=ungranted) is False


@pytest.mark.parametrize("make", WITHOUT_AUTHORITY.values(), ids=WITHOUT_AUTHORITY)
def test_can_submit_direct_refuses_without_authority(
    make: Callable[[], PartnerApplication], settings: Any
) -> None:
    settings.OPEN_SANDBOX = False

    assert can_submit_direct(make(), club=None) is False


def test_can_submit_direct_refuses_an_account() -> None:
    player = PlayerFactory.create()

    assert can_submit_direct(player.account, club=None) is False
    assert can_submit_direct(AnonymousUser(), club=None) is False


# Criteria 15 and 16: changing and voiding a direct match.


def test_the_submitting_app_changes_and_voids_its_direct_match(
    direct: PartnerApplication,
) -> None:
    match = _direct_match(direct)

    assert can_change_match(direct, match)
    assert can_void_match(direct, match)


@pytest.mark.parametrize("make", WITHOUT_AUTHORITY.values(), ids=WITHOUT_AUTHORITY)
def test_without_direct_authority_it_changes_and_voids_nothing(
    make: Callable[[], PartnerApplication], settings: Any
) -> None:
    settings.OPEN_SANDBOX = False
    application = make()
    match = _direct_match(application)

    assert not can_change_match(application, match)
    assert not can_void_match(application, match)


def test_an_app_never_changes_another_submitters_no_event_match(
    direct: PartnerApplication,
) -> None:
    other = _direct_match(direct_application())
    self_reported = MatchFactory.create()
    with_club = MatchFactory.create(club=ClubFactory.create())

    for match in (other, self_reported, with_club):
        assert not can_change_match(direct, match)
        assert not can_void_match(direct, match)


def test_the_app_still_voids_a_match_whose_club_does_not_grant_it(
    direct: PartnerApplication,
) -> None:
    """The correction needs the grant, in ``can_create_match`` (#556)."""
    match = _direct_match(direct, club=ClubFactory.create())

    assert can_change_match(direct, match)
    assert can_void_match(direct, match)


def test_a_missing_or_unsaved_match_is_refused(direct: PartnerApplication) -> None:
    assert not can_change_match(direct, Match())
    assert not can_void_match(direct, Match())
    gone = Match(pk=2**31 - 1)
    assert not can_change_match(direct, gone)
    assert not can_void_match(direct, gone)


def test_an_account_still_changes_no_direct_match(direct: PartnerApplication) -> None:
    match = _direct_match(direct)
    playing = match.participants.first()
    assert playing is not None

    assert not can_change_match(playing.player.account, match)
    assert not can_void_match(playing.player.account, match)


def test_direct_authority_does_not_widen_event_matches(
    direct: PartnerApplication,
) -> None:
    # An Event the app's Organizers do not act for stays refused.
    event = EventFactory.create(organizer=verified_organizer())
    match: Match = MatchFactory.create(
        by_application=True, submitted_by_application=direct, event=event
    )

    assert not can_change_match(direct, match)
    assert not can_void_match(direct, match)


# Criterion 7: the app cannot confirm; criterion 11: no Organizer level.


def test_no_organizer_level_on_a_direct_match(direct: PartnerApplication) -> None:
    match = _direct_match(direct)

    assert not can_confirm_as_organizer(direct, match)
    assert not settles_dispute(direct, match)


# Criterion 10: vouching at the player level.


def test_a_participant_vouches_at_the_player_level(
    direct: PartnerApplication,
) -> None:
    match: Match = DoublesMatchFactory.create(
        direct=True, submitted_by_application=direct, club=ClubFactory.create()
    )
    plain = _direct_match(direct)

    for made in (match, plain):
        for participant in made.participants.all():
            assert vouch_level(participant.player.account, made) is VouchLevel.PLAYER
        assert vouch_level(direct, made) is None
        assert vouch_level(UserFactory.create(), made) is None


# Criterion 11: players do not correct a direct match.


def test_players_do_not_correct_a_direct_match(direct: PartnerApplication) -> None:
    match = _direct_match(direct)
    teams: dict[str, list[int]] = {}
    for participant in match.participants.all():
        teams.setdefault(participant.team, []).append(participant.player_id)
    account = match.participants.first().player.account  # type: ignore[union-attr]

    assert not can_correct_as_player(account, match)
    assert (
        corrects_as_player(account, match, team_a_ids=teams["A"], team_b_ids=teams["B"])
        is None
    )


def test_players_still_correct_a_self_reported_match() -> None:
    match: Match = MatchFactory.create()
    account = match.participants.first().player.account  # type: ignore[union-attr]

    assert can_correct_as_player(account, match)


# Criterion 14: partner reads.


def test_partner_readable_covers_the_apps_direct_matches(
    direct: PartnerApplication,
) -> None:
    own = _direct_match(direct)
    other = _direct_match(direct_application())
    self_reported = MatchFactory.create()

    readable = set(
        Match.objects.filter(partner_readable(direct)).values_list("pk", flat=True)
    )

    assert own.pk in readable
    assert other.pk not in readable
    assert self_reported.pk not in readable


def test_reads_do_not_need_current_direct_authority(
    direct: PartnerApplication,
) -> None:
    own = _direct_match(direct)
    _write(direct, direct_approved_at=None, direct_approved_by=None)

    assert not has_direct_authority(direct)
    assert Match.objects.filter(partner_readable(direct), pk=own.pk).exists()


def test_grant_direct_authority_gives_it() -> None:
    application = approved_application()
    assert not has_direct_authority(application)

    grant_direct_authority(application)

    assert has_direct_authority(application)


def test_an_app_never_changes_its_old_self_reported_no_event_match(
    direct: PartnerApplication,
) -> None:
    # An older app match with no Event and the self_reported type (only
    # a raw write or the factory makes one) is not a direct match the app
    # may change or void.
    match: Match = MatchFactory.create(
        by_application=True, submitted_by_application=direct
    )
    assert match.match_type == MatchType.SELF_REPORTED

    assert not can_change_match(direct, match)
    assert not can_void_match(direct, match)


# The services and the workflow (Task 2 of #555): record_match's match
# type rules, status, duplicates, holds, disputes, corrections, voids,
# unusual flags, and notices.


def _teams(players: list[Player]) -> dict[str, Any]:
    return {
        "format": MatchFormat.DOUBLES,
        "team_a": players[:2],
        "team_b": players[2:],
        "played_on": WORKFLOW_PLAYED_ON,
    }


def _record(
    application: PartnerApplication,
    players: list[Player],
    *,
    games: Any = WORKFLOW_GAMES,
    match_type: str | None = MatchType.TOURNAMENT,
    **kwargs: Any,
) -> Match:
    return record_match(
        **_teams(players),
        games=games,
        submitted_by_application=application,
        match_type=match_type,
        **kwargs,
    ).match


def _issues(error: pytest.ExceptionInfo[MatchValidationError]) -> list[tuple[str, str]]:
    return [(issue.field, issue.code) for issue in error.value.issues]


def _match_events(match: Match, action: str) -> int:
    return AuditEvent.objects.filter(
        action=action,
        target_content_type=ContentType.objects.get_for_model(Match),
        target_object_id=str(match.pk),
    ).count()


def _member(event: Event) -> User:
    account: User = UserFactory.create()
    OrganizerMemberFactory.create(organizer=event.organizer, account=account)
    return account


# Criterion 4: the match type rules.


def test_a_direct_app_with_no_type_gets_match_type_required(
    direct: PartnerApplication, players: list[Player]
) -> None:
    with pytest.raises(MatchValidationError) as error:
        _record(direct, players, match_type=None)

    assert _issues(error) == [("match_type", "match_type_required")]
    assert not Match.objects.exists()


def test_a_direct_app_with_a_type_records_a_pending_match(
    direct: PartnerApplication, players: list[Player]
) -> None:
    match = _record(direct, players, match_type=MatchType.LEAGUE)

    assert match.status == MatchStatus.PENDING
    assert match.match_type == MatchType.LEAGUE


def test_a_self_reported_type_is_refused_on_a_direct_match(
    direct: PartnerApplication, players: list[Player]
) -> None:
    with pytest.raises(MatchValidationError) as error:
        _record(direct, players, match_type=MatchType.SELF_REPORTED)

    assert _issues(error) == [("match_type", "match_type_refused")]
    assert not Match.objects.exists()


@pytest.mark.parametrize("match_type", MatchType.values)
def test_an_account_sending_any_type_is_refused(
    match_type: str, players: list[Player]
) -> None:
    with pytest.raises(MatchValidationError) as error:
        record_match(
            **_teams(players),
            games=WORKFLOW_GAMES,
            submitted_by_user=players[0].account,
            match_type=match_type,
        )

    assert _issues(error) == [("match_type", "match_type_refused")]
    assert not Match.objects.exists()


def test_a_type_with_an_event_gets_match_type_with_event(
    event: Event, players: list[Player]
) -> None:
    member = _member(event)
    values: dict[str, Any] = {
        **_teams(players),
        "games": WORKFLOW_GAMES,
        "submitted_by_user": member,
        "event": event,
        "match_type": MatchType.LEAGUE,
    }

    with pytest.raises(MatchValidationError) as checked:
        check_match_submission(**values)
    with pytest.raises(MatchValidationError) as recorded:
        record_match(**values)

    assert _issues(checked) == [("match_type", "match_type_with_event")]
    assert _issues(recorded) == [("match_type", "match_type_with_event")]
    assert not Match.objects.exists()


def test_the_check_reports_a_missing_type_too(
    direct: PartnerApplication, players: list[Player]
) -> None:
    with pytest.raises(MatchValidationError) as error:
        check_match_submission(
            **_teams(players), games=WORKFLOW_GAMES, submitted_by_application=direct
        )

    assert _issues(error) == [("match_type", "match_type_required")]


def test_the_type_is_checked_after_the_inactive_players(
    direct: PartnerApplication, players: list[Player]
) -> None:
    account = players[3].account
    assert account is not None
    account.is_active = False
    account.save(update_fields=["is_active"])

    with pytest.raises(MatchValidationError) as error:
        _record(direct, players, match_type=None)

    assert _issues(error) == [("team_b", "unknown_player")]


def test_the_event_path_is_unchanged(
    event: Event, players: list[Player], signals: SignalLog
) -> None:
    member = _member(event)

    match = record_match(
        **_teams(players),
        games=WORKFLOW_GAMES,
        submitted_by_user=member,
        event=event,
    ).match

    assert match.status == MatchStatus.CONFIRMED
    assert match.match_type == event.kind
    assert _match_events(match, AuditAction.MATCH_CONFIRM) == 1
    assert signals.confirmed == [match.pk]


# Criteria 5 and 7: the stored type, pending creation, confirmation.


@pytest.mark.parametrize("match_type", DirectMatchType.values)
def test_a_direct_match_stores_the_label_and_is_pending(
    match_type: str,
    direct: PartnerApplication,
    players: list[Player],
    signals: SignalLog,
) -> None:
    match = _record(direct, players, match_type=match_type)

    match.refresh_from_db()
    assert match.match_type == match_type
    assert match.status == MatchStatus.PENDING
    assert match.event_id is None
    assert match.organizer_trial is False
    assert _match_events(match, AuditAction.MATCH_CONFIRM) == 0
    assert _match_events(match, AuditAction.MATCH_TRIAL_RECORD) == 1
    assert signals.confirmed == []


def test_one_player_per_team_confirms_a_direct_match(
    direct: PartnerApplication, players: list[Player], signals: SignalLog
) -> None:
    match = _record(direct, players)

    confirm_match(match, actor=players[0].account)
    assert Match.objects.get(pk=match.pk).status == MatchStatus.PENDING
    confirm_match(match, actor=players[2].account)

    assert Match.objects.get(pk=match.pk).status == MatchStatus.CONFIRMED
    assert signals.confirmed == [match.pk]


def test_the_app_cannot_confirm_its_direct_match(
    direct: PartnerApplication, players: list[Player]
) -> None:
    match = _record(direct, players)

    with pytest.raises(MatchActionDenied):
        confirm_match(match, actor=direct)


def test_a_direct_app_approved_by_two_moderators_records_one(
    players: list[Player],
) -> None:
    application = reviewable_application(ScopeSet.SUBMITTER)
    application.production_requested_at = None
    application.save(update_fields=["production_requested_at"])
    approve(application, ScopeSet.SUBMITTER)
    approve_direct(application, actor=reviewer(), reason="Made-up first review.")
    approve_direct(application, actor=reviewer(), reason="Made-up final review.")

    match = _record(application, players, match_type=MatchType.REC_VERIFIED)

    assert match.status == MatchStatus.PENDING
    assert match.match_type == MatchType.REC_VERIFIED


# Criterion 17: no direct authority, no submission.


@pytest.mark.parametrize("make", WITHOUT_AUTHORITY.values(), ids=WITHOUT_AUTHORITY)
def test_record_match_refuses_an_app_without_direct_authority(
    make: Callable[[], PartnerApplication], players: list[Player], settings: Any
) -> None:
    settings.OPEN_SANDBOX = False
    application = make()

    with pytest.raises(MatchPermissionDenied):
        _record(application, players)

    assert not Match.objects.exists()


def test_a_direct_match_with_a_club_is_refused(
    direct: PartnerApplication, players: list[Player]
) -> None:
    with pytest.raises(MatchPermissionDenied):
        _record(direct, players, club=ClubFactory.create())


def _withdraw_when(
    module: Any,
    name: str,
    application: PartnerApplication,
    *,
    locked_only: bool = False,
) -> Any:
    """Patch ``module.name`` to withdraw ``application``'s direct approval
    after it runs (with ``locked_only``, only when called with
    ``lock=True``), as a withdrawal that commits while the call waits on
    the application's row lock would."""
    real = getattr(module, name)

    def call_then_withdraw(*args: Any, **kwargs: Any) -> Any:
        result = real(*args, **kwargs)
        if not locked_only or kwargs.get("lock"):
            PartnerApplication.objects.filter(pk=application.pk).update(
                direct_approved_at=None,
                direct_approved_by=None,
                direct_trial_ended_at=None,
            )
        return result

    return mock.patch.object(module, name, call_then_withdraw)


def test_record_match_checks_direct_authority_again_under_the_lock(
    direct: PartnerApplication, players: list[Player]
) -> None:
    with (
        _withdraw_when(services, "refuse_inactive_players", direct, locked_only=True),
        pytest.raises(MatchPermissionDenied),
    ):
        _record(direct, players)

    assert not Match.objects.exists()


# Criterion 9: duplicates.


def test_an_exact_duplicate_of_a_direct_match_is_refused(
    direct: PartnerApplication, players: list[Player]
) -> None:
    match = _record(direct, players)

    with pytest.raises(DuplicateMatchError) as error:
        _record(direct, players)

    assert error.value.kind == DuplicateKind.DUPLICATE_MATCH
    assert error.value.existing_code == match.public_code
    assert Match.objects.count() == 1


def test_a_repeated_external_id_is_refused(
    direct: PartnerApplication, players: list[Player]
) -> None:
    match = _record(direct, players, external_id="made-up-ext-1")

    with pytest.raises(DuplicateMatchError) as error:
        _record(
            direct,
            players,
            games=((11, 1), (11, 2)),
            external_id="made-up-ext-1",
        )

    assert error.value.kind == DuplicateKind.DUPLICATE_EXTERNAL_ID
    assert error.value.existing_code == match.public_code


def test_a_direct_duplicate_never_confirms_a_pending_self_report(
    direct: PartnerApplication, pending: Match, players: list[Player]
) -> None:
    with pytest.raises(DuplicateMatchError) as error:
        _record(direct, players)

    assert error.value.kind == DuplicateKind.DUPLICATE_MATCH
    assert error.value.existing_code is None
    assert Match.objects.get(pk=pending.pk).status == MatchStatus.PENDING


def test_an_organizer_duplicate_never_confirms_a_pending_direct_match(
    direct: PartnerApplication,
    event: Event,
    players: list[Player],
    signals: SignalLog,
) -> None:
    match = _record(direct, players)

    with pytest.raises(DuplicateMatchError):
        record_match(
            **_teams(players),
            games=WORKFLOW_GAMES,
            submitted_by_user=_member(event),
            event=event,
        )

    assert Match.objects.get(pk=match.pk).status == MatchStatus.PENDING
    assert signals.confirmed == []


def test_a_near_duplicate_direct_match_is_held(
    direct: PartnerApplication, pending: Match, players: list[Player]
) -> None:
    match = _record(direct, players, games=((11, 1), (11, 2)))

    assert MatchFlag.objects.filter(
        match=match, reason=FlagReason.POSSIBLE_DUPLICATE, duplicate_of=pending
    ).exists()


# Criterion 10: holds are vouched for by the players, Club or not.


def _held_direct_with_club(
    application: PartnerApplication,
) -> tuple[Match, Match, MatchFlag, dict[str, list[Player]]]:
    """A direct match with a Club, held by a later, confirmed self-report
    with the same teams and date and other scores."""
    direct_made: Match = DoublesMatchFactory.create(
        direct=True,
        submitted_by_application=application,
        club=ClubFactory.create(),
        played_on=WORKFLOW_PLAYED_ON,
    )
    teams: dict[str, list[Player]] = {"A": [], "B": []}
    for participant in direct_made.participants.select_related("player"):
        teams[participant.team].append(participant.player)
    held_by = record_match(
        format=MatchFormat.DOUBLES,
        team_a=teams["A"],
        team_b=teams["B"],
        games=((11, 1), (11, 2)),
        played_on=WORKFLOW_PLAYED_ON,
        submitted_by_user=teams["A"][0].account,
    ).match
    mark_confirmed(held_by)
    flag = MatchFlag.objects.get(match=held_by, duplicate_of=direct_made)
    return direct_made, held_by, flag, teams


def test_a_direct_match_with_a_club_is_vouched_for_by_each_team(
    direct: PartnerApplication,
) -> None:
    direct_made, _held_by, flag, teams = _held_direct_with_club(direct)
    a_account = teams["A"][0].account
    b_account = teams["B"][0].account
    assert a_account is not None
    assert b_account is not None

    assert direct_made.pk in set(
        vouchable_holds(a_account).values_list("pk", flat=True)
    )
    assert direct_made.pk in set(
        _unvouched_by_team(teams["A"][0]).values_list("pk", flat=True)
    )
    vouch_for_match(direct_made, actor=a_account)
    assert not _flag_vouched(flag, direct_made.pk)
    vouch_for_match(direct_made, actor=b_account)

    assert _flag_vouched(flag, direct_made.pk)
    assert direct_made.pk not in set(
        _unvouched_by_team(teams["A"][0]).values_list("pk", flat=True)
    )


def test_a_direct_match_with_no_club_is_listed_for_vouching(
    direct: PartnerApplication, pending: Match, players: list[Player]
) -> None:
    mark_confirmed(pending)
    match = _record(direct, players, games=((11, 1), (11, 2)))
    account = players[2].account
    assert account is not None

    assert match.pk in set(vouchable_holds(account).values_list("pk", flat=True))


# Criterion 11: disputes.


def test_a_dispute_on_a_direct_match_ends_by_withdrawal(
    direct: PartnerApplication, players: list[Player]
) -> None:
    match = _record(direct, players)
    disputer = players[2].account
    assert disputer is not None

    dispute_match(match, actor=disputer)
    assert Match.objects.get(pk=match.pk).status == MatchStatus.DISPUTED
    withdraw_dispute(match, actor=disputer)

    assert Match.objects.get(pk=match.pk).status == MatchStatus.PENDING


def test_the_app_neither_corrects_nor_voids_a_disputed_direct_match(
    direct: PartnerApplication, players: list[Player]
) -> None:
    match = _record(direct, players)
    dispute_match(match, actor=players[2].account)

    with pytest.raises(MatchStateError):
        edit_match(match, actor=direct, **_teams(players), games=((11, 1), (11, 2)))
    with pytest.raises(MatchStateError):
        void_match(match, actor=direct)

    assert Match.objects.get(pk=match.pk).status == MatchStatus.DISPUTED
    assert Match.objects.count() == 1


def test_the_dispute_notice_offers_no_player_correction(
    direct: PartnerApplication, players: list[Player]
) -> None:
    match = _record(direct, players)
    dispute_match(match, actor=players[2].account)
    match.refresh_from_db()
    account = User.objects.get(pk=players[0].account_id)

    message = render_dispute_notice(
        account, match, team="A", ends_on=WORKFLOW_PLAYED_ON
    )

    assert "The player who disputed it can withdraw" in message.body
    assert "Either team can correct" not in message.body
    assert not can_correct_as_player(account, match)


# Criterion 15: corrections.


@pytest.mark.parametrize("confirm_first", [False, True])
def test_the_apps_correction_keeps_the_type_and_stays_pending(
    confirm_first: bool,
    direct: PartnerApplication,
    players: list[Player],
    signals: SignalLog,
) -> None:
    match = _record(
        direct, players, match_type=MatchType.LEAGUE, external_id="made-up-ext-2"
    )
    if confirm_first:
        confirm_match(match, actor=players[0].account)
        confirm_match(match, actor=players[2].account)

    end_direct_trial_for_test(direct)

    corrected = edit_match(
        match, actor=direct, **_teams(players), games=((11, 1), (11, 2))
    )

    corrected.refresh_from_db()
    assert corrected.corrects_id == match.pk
    assert corrected.status == MatchStatus.PENDING
    assert corrected.match_type == MatchType.LEAGUE
    assert corrected.submitted_by_application_id == direct.pk
    assert corrected.submitted_by_user_id is None
    assert corrected.event_id is None
    assert corrected.club_id is None
    assert corrected.external_id == "made-up-ext-2"
    assert Match.objects.get(pk=match.pk).status == MatchStatus.VOIDED
    assert corrected.pk not in signals.confirmed


def test_edit_match_checks_direct_authority_again_under_the_lock(
    direct: PartnerApplication, players: list[Player]
) -> None:
    match = _record(direct, players)
    end_direct_trial_for_test(direct)

    with (
        _withdraw_when(workflow, "hold_organizer_trial", direct),
        pytest.raises(MatchActionDenied),
    ):
        edit_match(match, actor=direct, **_teams(players), games=((11, 1), (11, 2)))

    assert Match.objects.get(pk=match.pk).status == MatchStatus.PENDING
    assert Match.objects.count() == 1


# Criterion 16: voids.


@pytest.mark.parametrize("confirm_first", [False, True])
def test_the_app_voids_its_direct_match(
    confirm_first: bool, direct: PartnerApplication, players: list[Player]
) -> None:
    match = _record(direct, players)
    if confirm_first:
        confirm_match(match, actor=players[0].account)
        confirm_match(match, actor=players[2].account)

    end_direct_trial_for_test(direct)

    void_match(match, actor=direct)

    assert Match.objects.get(pk=match.pk).status == MatchStatus.VOIDED
    assert _match_events(match, AuditAction.MATCH_VOID) == 1


def test_void_match_checks_direct_authority_again_under_the_lock(
    direct: PartnerApplication, players: list[Player]
) -> None:
    match = _record(direct, players)
    end_direct_trial_for_test(direct)

    with (
        _withdraw_when(workflow, "hold_organizer_trial", direct),
        pytest.raises(MatchActionDenied),
    ):
        void_match(match, actor=direct)

    assert Match.objects.get(pk=match.pk).status == MatchStatus.PENDING


# Criterion 17: suspension and withdrawal end changes and voids.


def _suspend(application: PartnerApplication) -> None:
    _write(application, suspended_at=timezone.now())


def _withdraw(application: PartnerApplication) -> None:
    _write(application, direct_approved_at=None, direct_approved_by=None)


@pytest.mark.parametrize("end", [_suspend, _withdraw], ids=["suspended", "withdrawn"])
def test_after_direct_authority_ends_nothing_changes(
    end: Callable[[PartnerApplication], None],
    direct: PartnerApplication,
    players: list[Player],
) -> None:
    match = _record(direct, players)
    end(direct)

    with pytest.raises(MatchPermissionDenied):
        _record(direct, players, games=((11, 1), (11, 2)))
    with pytest.raises(MatchActionDenied):
        edit_match(match, actor=direct, **_teams(players), games=((11, 1), (11, 2)))
    with pytest.raises(MatchActionDenied):
        void_match(match, actor=direct)

    assert Match.objects.count() == 1
    assert Match.objects.get(pk=match.pk).status == MatchStatus.PENDING


# Criterion 12: unusual submission flags.


def _rules(match: Match) -> set[str]:
    return set(
        MatchFlag.objects.filter(
            match=match, reason=FlagReason.UNUSUAL_SUBMISSION
        ).values_list("rule", flat=True)
    )


def test_a_direct_match_gets_first_matches(
    direct: PartnerApplication, players: list[Player], settings: Any
) -> None:
    settings.UNUSUAL_SUBMISSION_FIRST_MATCHES = 1
    first = _record(direct, players)
    second = _record(direct, [PlayerFactory.create() for _ in range(4)])

    assert FlagRule.FIRST_MATCHES in _rules(first)
    assert FlagRule.FIRST_MATCHES not in _rules(second)


def test_direct_matches_count_toward_the_apps_daily_volume(
    direct: PartnerApplication, players: list[Player], settings: Any
) -> None:
    settings.UNUSUAL_SUBMISSION_DAILY_MATCHES = 1
    first = _record(direct, players)
    second = _record(direct, [PlayerFactory.create() for _ in range(4)])

    assert FlagRule.DAILY_VOLUME not in _rules(first)
    assert FlagRule.DAILY_VOLUME in _rules(second)


def test_a_correction_is_never_flagged(
    direct: PartnerApplication, players: list[Player], settings: Any
) -> None:
    settings.UNUSUAL_SUBMISSION_FIRST_MATCHES = 5
    match = _record(direct, players)
    end_direct_trial_for_test(direct)

    corrected = edit_match(
        match, actor=direct, **_teams(players), games=((11, 1), (11, 2))
    )

    assert _rules(corrected) == set()


def test_direct_matches_leave_the_organizer_counts_alone(
    direct: PartnerApplication,
    event: Event,
    players: list[Player],
    settings: Any,
) -> None:
    settings.UNUSUAL_SUBMISSION_FIRST_MATCHES = 1
    _record(direct, [PlayerFactory.create() for _ in range(4)])

    event_match = record_match(
        **_teams(players),
        games=WORKFLOW_GAMES,
        submitted_by_user=_member(event),
        event=event,
    ).match

    assert FlagRule.FIRST_MATCHES in _rules(event_match)


# Criterion 13: notices.


def test_a_trial_direct_match_sends_a_request_and_no_recorded_notice(
    direct: PartnerApplication, players: list[Player]
) -> None:
    with (
        mock.patch.object(services, "schedule_recorded_notice") as recorded,
        mock.patch.object(services, "schedule_trial_notice") as trial,
    ):
        _record(direct, players)

    recorded.assert_not_called()
    trial.assert_called_once()
