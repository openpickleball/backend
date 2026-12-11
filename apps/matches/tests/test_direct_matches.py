"""Direct matches: an app with direct authority records a match with no
Event (issue #555, ADR 0128).

These tests cover the model, the check constraint, and the permission
rules. A direct match has no Event and an application submitter, and
stores the app's label (``tournament``, ``league``, or ``rec_verified``).
Only an application with direct authority (``has_direct_authority``)
submits, changes, or voids one, and only with no Club until #556 (D2).
Made-up data only.
"""

from collections.abc import Callable
from datetime import date
from typing import Any

import pytest
from django.contrib.auth.models import AnonymousUser
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.accounts.tests.factories import UserFactory
from apps.clubs.models import Club
from apps.clubs.tests.factories import ClubFactory, verified_organizer
from apps.events.tests.factories import EventFactory
from apps.matches.models import (
    DIRECT_MATCH_TYPES,
    DirectMatchType,
    Match,
    MatchFormat,
    MatchType,
    direct_match_q,
)
from apps.matches.permissions import (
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
from apps.matches.tests.factories import (
    DoublesMatchFactory,
    MatchFactory,
    direct_application,
    grant_direct_authority,
)
from apps.partners.models import PartnerApplication
from apps.partners.scopes import ScopeSet
from apps.partners.tests.factories import (
    PartnerApplicationFactory,
    approved_application,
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


@pytest.mark.parametrize("with_club", [False, True])
def test_the_database_refuses_a_self_reported_direct_match_with_a_club(
    with_club: bool,
) -> None:
    values: dict[str, Any] = {
        "format": MatchFormat.SINGLES,
        "played_on": PLAYED_ON,
        "best_of": 1,
        "submitted_by_application": PartnerApplicationFactory.create(),
        "external_id": "made-up-direct-1",
        "match_type": MatchType.SELF_REPORTED,
        "club": ClubFactory.create(),
    }
    # Without a Club an application's self_reported match still passes the
    # old alternative (the by_application factory relies on it); the
    # service refuses it, not the database.
    if not with_club:
        values.pop("club")
        Match.objects.create(**values)
        return
    with (
        transaction.atomic(),
        pytest.raises(IntegrityError, match="matches_match_match_type_fits_source"),
    ):
        Match.objects.create(**values)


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


def test_a_direct_match_with_a_club_is_refused_for_every_actor(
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


def test_can_submit_direct_needs_authority_and_no_club(
    direct: PartnerApplication,
) -> None:
    assert can_submit_direct(direct, names_club=False) is True
    assert can_submit_direct(direct, names_club=True) is False


@pytest.mark.parametrize("make", WITHOUT_AUTHORITY.values(), ids=WITHOUT_AUTHORITY)
def test_can_submit_direct_refuses_without_authority(
    make: Callable[[], PartnerApplication], settings: Any
) -> None:
    settings.OPEN_SANDBOX = False

    assert can_submit_direct(make(), names_club=False) is False


def test_can_submit_direct_refuses_an_account() -> None:
    player = PlayerFactory.create()

    assert can_submit_direct(player.account, names_club=False) is False
    assert can_submit_direct(AnonymousUser(), names_club=False) is False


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


def test_a_direct_match_with_a_club_is_not_changed_until_556(
    direct: PartnerApplication,
) -> None:
    match = _direct_match(direct, club=ClubFactory.create())

    assert not can_change_match(direct, match)
    assert not can_void_match(direct, match)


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
