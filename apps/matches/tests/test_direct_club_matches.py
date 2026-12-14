"""A direct match that names a Club, under the Club's grant (#556, ADR 0128).

An application with direct authority names a Club on a match with no
Event only while that Club grants it. The grant gives that one right. A
correction, the application's vouch, and a moderator's release put a
result under the Club's name, so they need the grant too; a void does
not. In every other rule such a match is a direct match like any other.
Made-up data only.
"""

from collections.abc import Callable
from datetime import date
from typing import Any

import pytest
from django.contrib.auth.models import AnonymousUser
from django.utils import timezone

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs.models import Club
from apps.clubs.tests.factories import (
    ClubFactory,
    ClubOrganizerGrantFactory,
    ClubRoleFactory,
    OrganizerMemberFactory,
    verified_organizer,
)
from apps.events.tests.factories import EventFactory
from apps.matches import emails
from apps.matches.models import (
    FlagReason,
    Match,
    MatchFlag,
    MatchFormat,
    MatchStatus,
    MatchType,
    SubmissionBatch,
)
from apps.matches.permissions import (
    MatchActionDenied,
    MatchPermissionDenied,
    MatchSubmission,
    VouchLevel,
    can_change_match,
    can_confirm_as_organizer,
    can_create_match,
    can_submit_direct,
    can_submit_for_event,
    can_void_match,
    club_grants_application,
    partner_readable,
    settles_direct_dispute,
    vouch_level,
)
from apps.matches.services import RecordedMatch, record_match
from apps.matches.tests.conftest import WORKFLOW_GAMES, WORKFLOW_PLAYED_ON
from apps.matches.tests.factories import direct_application, end_direct_trial_for_test
from apps.matches.unusual import unusual_rules
from apps.matches.workflow import (
    MyMatchState,
    confirm_match,
    dispute_match,
    edit_match,
    my_matches,
    release_application_matches,
    void_match,
    vouch_for_match,
    vouchable_holds,
    withdraw_dispute,
)
from apps.partners.models import ClubApplicationGrant, PartnerApplication
from apps.partners.scopes import ScopeSet
from apps.partners.tests.factories import (
    ClubApplicationGrantFactory,
    OrganizerApplicationGrantFactory,
    approved_application,
)
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

OTHER_GAMES = ((11, 1), (11, 2))
REASON = "Made-up reason."


def _write(application: PartnerApplication, **values: Any) -> PartnerApplication:
    for name, value in values.items():
        setattr(application, name, value)
    application.save(update_fields=list(values))
    return application


# Each takes direct authority away from an application that has it.
LOSSES: dict[str, Callable[[PartnerApplication], object]] = {
    "suspended": lambda app: _write(app, suspended_at=timezone.now()),
    "revoked": lambda app: _write(
        app,
        revoked_at=timezone.now(),
        approved_at=None,
        approved_by=None,
        scope_set=ScopeSet.NONE,
        direct_approved_at=None,
        direct_approved_by=None,
        direct_trial_ended_at=None,
    ),
    "withdrawn": lambda app: _write(
        app,
        direct_approved_at=None,
        direct_approved_by=None,
        direct_trial_ended_at=None,
    ),
    "narrowed": lambda app: _write(app, scope_set=ScopeSet.READ_ONLY),
}


@pytest.fixture
def app() -> PartnerApplication:
    """An application with direct authority, out of its trial."""
    return direct_application(trial=False)


@pytest.fixture
def club(app: PartnerApplication) -> Club:
    """A Club that grants ``app``."""
    made: Club = ClubApplicationGrantFactory.create(application=app).club
    return made


@pytest.fixture
def players() -> list[Player]:
    return [PlayerFactory.create() for _ in range(4)]


def _ungrant(club: Club) -> None:
    ClubApplicationGrant.objects.filter(club=club).delete()


def _content(players: list[Player], **values: Any) -> dict[str, Any]:
    return {
        "format": MatchFormat.DOUBLES,
        "team_a": players[:2],
        "team_b": players[2:],
        "games": WORKFLOW_GAMES,
        "played_on": WORKFLOW_PLAYED_ON,
        **values,
    }


def _record(
    app: PartnerApplication, players: list[Player], club: Club | None, **values: Any
) -> RecordedMatch:
    return record_match(
        submitted_by_application=app,
        match_type=MatchType.LEAGUE,
        club=club,
        **_content(players, **values),
    )


def _send(
    app: PartnerApplication, players: list[Player], club: Club | None, **values: Any
) -> Match:
    return _record(app, players, club, **values).match


def _submission(players: list[Player], club: Club | None) -> MatchSubmission:
    return MatchSubmission(
        event=None, club=club, player_ids=frozenset(p.pk for p in players)
    )


def _status(match: Match) -> str:
    return str(Match.objects.values_list("status", flat=True).get(pk=match.pk))


# The grant, and who may name a Club (A1, A7, A8).


def test_only_the_granting_club_and_the_granted_application_match(
    app: PartnerApplication, club: Club
) -> None:
    assert club_grants_application(app, club.pk)
    assert not club_grants_application(app, ClubFactory.create().pk)
    assert not club_grants_application(direct_application(), club.pk)

    _ungrant(club)

    assert not club_grants_application(app, club.pk)


def test_a_granted_application_may_name_the_club(
    app: PartnerApplication, club: Club, players: list[Player]
) -> None:
    assert can_create_match(app, _submission(players, club))
    assert can_submit_direct(app, club=club.public_code)
    # A code is read as it is everywhere: any case, with spaces around it.
    assert can_submit_direct(app, club=f" {club.public_code.lower()} ")


def test_no_other_club_application_or_account_may(
    app: PartnerApplication, club: Club, players: list[Player]
) -> None:
    other_club = ClubFactory.create()
    other_app = direct_application()
    admin: User = UserFactory.create(mfa=True)
    ClubRoleFactory.create(club=club, account=admin)

    for actor, named in (
        (app, other_club),
        (other_app, club),
        (admin, club),
        (players[0].account, club),
        (AnonymousUser(), club),
    ):
        assert not can_create_match(actor, _submission(players, named))
        assert not can_submit_direct(actor, club=named.public_code)


def test_an_unsaved_club_is_refused(
    app: PartnerApplication, players: list[Player]
) -> None:
    assert not can_create_match(app, _submission(players, Club(name="Made-up Club")))


@pytest.mark.parametrize("code", ["", "not a code", "C-ZZZZ-ZZZZ", "C-" + "0" * 400])
def test_a_code_of_no_club_is_refused(app: PartnerApplication, code: str) -> None:
    assert not can_submit_direct(app, club=code)


@pytest.mark.parametrize("lose", LOSSES.values(), ids=LOSSES)
def test_the_grant_gives_nothing_without_direct_authority(
    app: PartnerApplication,
    club: Club,
    players: list[Player],
    lose: Callable[[PartnerApplication], object],
) -> None:
    match = _send(app, players, club)

    lose(app)

    assert ClubApplicationGrant.objects.filter(club=club, application=app).exists()
    assert not can_submit_direct(app, club=club.public_code)
    assert not can_create_match(app, _submission(players, club))
    assert not can_change_match(app, match)
    assert not can_void_match(app, match)
    assert vouch_level(app, match) is None
    with pytest.raises(MatchPermissionDenied):
        _send(app, players, club, games=OTHER_GAMES)


def test_an_application_without_direct_approval_gets_nothing_from_a_grant(
    players: list[Player],
) -> None:
    application = approved_application()
    club = ClubApplicationGrantFactory.create(application=application).club

    assert not can_submit_direct(application, club=club.public_code)
    with pytest.raises(MatchPermissionDenied):
        _send(application, players, club)


def test_the_grant_gives_no_right_on_an_event_match(
    app: PartnerApplication, club: Club, players: list[Player]
) -> None:
    organizer = verified_organizer()
    event = EventFactory.create(organizer=organizer)
    named = MatchSubmission(
        event=event, club=club, player_ids=frozenset(p.pk for p in players)
    )

    assert not can_submit_for_event(app, event)
    OrganizerApplicationGrantFactory.create(organizer=organizer, application=app)
    assert can_submit_for_event(app, event)
    assert not can_create_match(app, named)

    # The Club's grant to the Organizer is the one that counts there.
    ClubOrganizerGrantFactory.create(club=club, organizer=organizer)
    _ungrant(club)
    assert can_create_match(app, named)


# Recording.


def test_a_granted_club_is_stored_and_the_match_counts(
    app: PartnerApplication, club: Club, players: list[Player]
) -> None:
    recorded = _record(app, players, club)

    assert recorded.created
    match = Match.objects.get(pk=recorded.match.pk)
    assert (match.club, match.event) == (club, None)
    assert match.match_type == MatchType.LEAGUE
    assert match.status == MatchStatus.CONFIRMED
    assert match.is_counted()


def test_an_ungranted_club_writes_nothing(
    app: PartnerApplication, players: list[Player]
) -> None:
    with pytest.raises(MatchPermissionDenied):
        _send(app, players, ClubFactory.create())

    assert not Match.objects.exists()


def test_in_the_trial_it_waits_and_the_application_cannot_confirm_it(
    players: list[Player],
) -> None:
    app = direct_application()
    club = ClubApplicationGrantFactory.create(application=app).club
    match = _send(app, players, club)

    assert match.application_trial
    assert _status(match) == MatchStatus.PENDING
    assert not can_confirm_as_organizer(app, match)
    with pytest.raises(MatchActionDenied):
        confirm_match(match, actor=app)

    confirm_match(match, actor=players[0].account)
    confirm_match(match, actor=players[2].account)
    assert _status(match) == MatchStatus.CONFIRMED


def test_a_club_admin_gets_no_right_over_the_match(
    app: PartnerApplication, club: Club, players: list[Player]
) -> None:
    admin: User = UserFactory.create(mfa=True)
    ClubRoleFactory.create(club=club, account=admin)
    match = _send(app, players, club)

    assert not can_change_match(admin, match)
    assert not can_void_match(admin, match)
    assert vouch_level(admin, match) is None


def test_a_resend_without_the_club_is_still_a_repeat(
    app: PartnerApplication, club: Club, players: list[Player]
) -> None:
    """Leaving the Club out settles nothing a player disputed."""
    match = _send(app, players, club)
    dispute_match(match, actor=players[0].account)
    void_match(match, actor=app, reason=REASON)

    again = _send(app, players, None)

    assert again.application_trial
    assert again.status == MatchStatus.PENDING


# After the Club removed the grant (A2).


def test_removing_the_grant_keeps_the_match_and_the_reads(
    app: PartnerApplication, club: Club, players: list[Player]
) -> None:
    match = _send(app, players, club)

    _ungrant(club)

    stored = Match.objects.get(pk=match.pk)
    assert stored.club == club
    assert stored.is_counted()
    assert Match.objects.filter(partner_readable(app), pk=match.pk).exists()
    with pytest.raises(MatchPermissionDenied):
        _send(app, players, club, games=OTHER_GAMES)


def test_a_correction_needs_the_grant(
    app: PartnerApplication, club: Club, players: list[Player]
) -> None:
    corrected = edit_match(
        _send(app, players, club), actor=app, **_content(players, games=OTHER_GAMES)
    )
    assert corrected.club == club
    assert corrected.match_type == MatchType.LEAGUE
    assert corrected.status == MatchStatus.CONFIRMED
    _ungrant(club)

    with pytest.raises(MatchActionDenied):
        edit_match(corrected, actor=app, **_content(players))

    assert _status(corrected) == MatchStatus.CONFIRMED
    assert Match.objects.count() == 2


def test_a_correction_of_a_disputed_match_needs_the_grant(
    app: PartnerApplication, club: Club, players: list[Player]
) -> None:
    match = dispute_match(_send(app, players, club), actor=players[0].account)
    _ungrant(club)

    with pytest.raises(MatchActionDenied):
        edit_match(match, actor=app, reason=REASON, **_content(players))

    assert _status(match) == MatchStatus.DISPUTED


@pytest.mark.parametrize("disputed", [False, True])
@pytest.mark.parametrize("granted", [True, False])
def test_a_void_needs_no_grant(
    app: PartnerApplication,
    club: Club,
    players: list[Player],
    granted: bool,
    disputed: bool,
) -> None:
    match = _send(app, players, club)
    if disputed:
        dispute_match(match, actor=players[0].account)
    if not granted:
        _ungrant(club)

    assert settles_direct_dispute(app, match)
    assert can_void_match(app, match)
    void_match(match, actor=app, reason=REASON if disputed else "")

    assert _status(match) == MatchStatus.VOIDED


def test_the_players_keep_their_actions_without_the_grant(
    players: list[Player],
) -> None:
    app = direct_application()
    club = ClubApplicationGrantFactory.create(application=app).club
    match = _send(app, players, club)
    _ungrant(club)

    confirm_match(match, actor=players[0].account)
    confirm_match(match, actor=players[2].account)
    assert _status(match) == MatchStatus.CONFIRMED
    dispute_match(match, actor=players[0].account)
    assert _status(match) == MatchStatus.DISPUTED
    withdraw_dispute(match, actor=players[0].account)
    assert _status(match) == MatchStatus.CONFIRMED


# Vouching for a held match.


def _held(
    app: PartnerApplication, players: list[Player], club: Club
) -> tuple[Match, MatchFlag]:
    """A match naming ``club``, held by a possible duplicate of an earlier
    one the players reported and confirmed."""
    report = record_match(
        submitted_by_user=players[0].account, **_content(players, games=OTHER_GAMES)
    ).match
    confirm_match(report, actor=players[0].account)
    confirm_match(report, actor=players[2].account)
    match = _send(app, players, club)
    flag = MatchFlag.objects.get(match=match, reason=FlagReason.POSSIBLE_DUPLICATE)
    assert not match.is_counted()
    return match, flag


def _hold_notice(match: Match, player: Player) -> str:
    message = emails.render_hold_notice(
        player.account, match, team="A", ends_on=WORKFLOW_PLAYED_ON
    )
    return str(message.body)


def test_the_application_vouches_only_under_the_grant(
    app: PartnerApplication, club: Club, players: list[Player]
) -> None:
    match, _flag = _held(app, players, club)
    assert vouch_level(app, match) is VouchLevel.ORGANIZER
    assert "unless the app that sent" in _hold_notice(match, players[0])

    _ungrant(club)

    assert vouch_level(app, match) is None
    assert "unless the app that sent" not in _hold_notice(match, players[0])
    with pytest.raises(MatchActionDenied):
        vouch_for_match(match, actor=app)


def test_the_application_vouches_for_its_whole_side(
    app: PartnerApplication, club: Club, players: list[Player]
) -> None:
    match, flag = _held(app, players, club)

    vouch_for_match(match, actor=app)

    assert match not in my_matches(players[0], [MyMatchState.NEEDS_YOU])
    other_side = flag.duplicate_of
    assert other_side is not None
    vouch_for_match(other_side, actor=players[0].account)
    vouch_for_match(other_side, actor=players[2].account)
    assert Match.objects.get(pk=match.pk).is_counted()


def test_the_players_vouch_for_it_without_the_grant(
    app: PartnerApplication, club: Club, players: list[Player]
) -> None:
    match, flag = _held(app, players, club)
    _ungrant(club)
    other_side = flag.duplicate_of
    assert other_side is not None

    for player in (players[0], players[2]):
        assert player.account is not None
        assert match in vouchable_holds(player.account)
        assert match in my_matches(player, [MyMatchState.NEEDS_YOU])
        vouch_for_match(match, actor=player.account)
        vouch_for_match(other_side, actor=player.account)

    assert Match.objects.get(pk=match.pk).is_counted()


def test_voiding_its_other_match_lifts_the_hold_without_the_grant(
    app: PartnerApplication, club: Club, players: list[Player]
) -> None:
    """Accepted (ADR 0128): the match was recorded under the grant, and the
    void files nothing new under the Club's name."""
    other = _send(app, players, None, games=OTHER_GAMES)
    match = _send(app, players, club)
    assert MatchFlag.objects.filter(match=match, duplicate_of=other).exists()
    assert not match.is_counted()
    _ungrant(club)

    void_match(other, actor=app)

    assert Match.objects.get(pk=match.pk).is_counted()


# A moderator's release of a trial match.


def test_a_release_refuses_a_match_whose_club_removed_the_grant(
    players: list[Player], moderator: User
) -> None:
    app = direct_application()
    kept, removed = (
        ClubApplicationGrantFactory.create(application=app).club for _ in range(2)
    )
    released = _send(app, players, kept)
    refused = _send(app, [PlayerFactory.create() for _ in range(4)], removed)
    _ungrant(removed)

    result = release_application_matches(
        app, recorded_since=date(2020, 1, 1), actor=moderator, reason=REASON
    )

    assert (result.released, result.skipped, result.refused) == (1, 0, 1)
    assert _status(released) == MatchStatus.CONFIRMED
    assert _status(refused) == MatchStatus.PENDING
    assert not AuditEvent.objects.filter(
        action=AuditAction.MATCH_CONFIRM, target_object_id=str(refused.pk)
    ).exists()


# Everywhere else it is a direct match, not a legacy Club-only one.


def test_the_submission_flags_treat_it_as_a_direct_match(
    app: PartnerApplication, club: Club, players: list[Player]
) -> None:
    with_club = _send(app, players, club)
    without = _send(app, [PlayerFactory.create() for _ in range(4)], None)

    assert unusual_rules(with_club) == unusual_rules(without) != []


def test_a_batch_takes_matches_with_and_without_a_club(
    app: PartnerApplication, club: Club, players: list[Player]
) -> None:
    batch = SubmissionBatch.objects.create(submitted_by_application=app)

    named = _send(app, players, club, submission_batch=batch)
    plain = _send(
        app, [PlayerFactory.create() for _ in range(4)], None, submission_batch=batch
    )

    assert named.club == club
    assert plain.club is None


def test_a_member_of_an_organizer_the_club_allows_gets_nothing(
    app: PartnerApplication, club: Club, players: list[Player]
) -> None:
    organizer = verified_organizer()
    ClubOrganizerGrantFactory.create(club=club, organizer=organizer)
    member: User = UserFactory.create(mfa=True)
    OrganizerMemberFactory.create(organizer=organizer, account=member)
    match = _send(app, players, club)

    assert not can_change_match(member, match)
    assert vouch_level(member, match) is None


def test_the_trial_end_does_not_depend_on_the_club(players: list[Player]) -> None:
    app = direct_application()
    club = ClubApplicationGrantFactory.create(application=app).club
    trial_match = _send(app, players, club)
    end_direct_trial_for_test(app)

    # A trial match stays with its players after the trial.
    assert vouch_level(app, trial_match) is None
    assert can_void_match(app, trial_match)
