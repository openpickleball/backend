"""A Club's grant that goes while a direct match's write runs (#556).

``record_match``, ``edit_match``, ``vouch_for_match``, and a moderator's
release of a match that names a Club read the grant again under share
locks on the Club, the application, and the grant, in that order
(``hold_direct_authority``). A removal that holds its locks first makes
the write wait and then refuses it. A removal that comes second waits
for the write. Neither order may deadlock, for the Club's own removal,
a staff delete of the grant row, or the deletion of the application.

Runs in real transactions on two connections. The Audit Events are
switched off, so none is left for the teardown's flush. Made-up data
only.
"""

import threading
from collections.abc import Callable
from datetime import date
from typing import Any

import pytest
from django.db import connection, transaction

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.audit import access
from apps.audit.access import delete_access_row, record_cascaded_removals
from apps.clubs.models import Club
from apps.clubs.tests.factories import ClubRoleFactory
from apps.matches import services, workflow
from apps.matches.models import Match, MatchFormat, MatchStatus, MatchType, MatchVouch
from apps.matches.permissions import MatchActionDenied, MatchPermissionDenied
from apps.matches.services import record_match
from apps.matches.tests.conftest import WORKFLOW_GAMES, WORKFLOW_PLAYED_ON
from apps.matches.tests.factories import direct_application
from apps.matches.tests.test_direct_authority_race import _waits_on_a_lock
from apps.matches.workflow import (
    confirm_match,
    edit_match,
    release_application_matches,
    void_match,
    vouch_for_match,
)
from apps.partners.club_grants import remove_club_grant
from apps.partners.models import ClubApplicationGrant, PartnerApplication
from apps.partners.tests.factories import ClubApplicationGrantFactory
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory
from apps.ratings import services as rating_services

pytestmark = pytest.mark.django_db(transaction=True)

REASON = "Made-up reason."
OTHER_GAMES = ((11, 1), (11, 2))


@pytest.fixture(autouse=True)
def _no_audit(monkeypatch: pytest.MonkeyPatch) -> None:
    # The audit table refuses the teardown's flush once it has a row.
    for module in (services, workflow, rating_services):
        monkeypatch.setattr(module, "record_event", lambda **kwargs: None)
    monkeypatch.setattr(access, "_record", lambda *args, **kwargs: None)


@pytest.fixture
def players() -> list[Player]:
    return [PlayerFactory.create() for _ in range(4)]


@pytest.fixture
def application() -> PartnerApplication:
    return direct_application(trial=False)


@pytest.fixture
def grant(application: PartnerApplication) -> ClubApplicationGrant:
    made: ClubApplicationGrant = ClubApplicationGrantFactory.create(
        application=application
    )
    return made


@pytest.fixture
def admin(grant: ClubApplicationGrant) -> User:
    account: User = UserFactory.create(mfa=True)
    ClubRoleFactory.create(club=grant.club, account=account)
    return account


def _content(players: list[Player], **values: Any) -> dict[str, Any]:
    return {
        "format": MatchFormat.DOUBLES,
        "team_a": players[:2],
        "team_b": players[2:],
        "games": WORKFLOW_GAMES,
        "played_on": WORKFLOW_PLAYED_ON,
        **values,
    }


def _send(application: PartnerApplication, players: list[Player], club: Club) -> Match:
    return record_match(
        submitted_by_application=application,
        match_type=MatchType.LEAGUE,
        club=club,
        **_content(players),
    ).match


# The ways a grant goes, each inside the caller's transaction.


def _by_the_club(grant: ClubApplicationGrant, admin: User) -> None:
    remove_club_grant(grant.club_id, grant.application.client_id, actor=admin)


def _by_staff(grant: ClubApplicationGrant, admin: User) -> None:
    delete_access_row(ClubApplicationGrant.objects.get(pk=grant.pk), actor=None)


def _with_the_application(grant: ClubApplicationGrant, admin: User) -> None:
    rows = PartnerApplication.objects.filter(pk=grant.application_id)
    record_cascaded_removals(rows, actor=None)
    rows.delete()


Removal = Callable[[ClubApplicationGrant, User], None]
REMOVALS: dict[str, Removal] = {
    "club": _by_the_club,
    "staff": _by_staff,
    "application_deleted": _with_the_application,
}


def _race(
    first: Callable[[], object], second: Callable[[], object]
) -> tuple[dict[str, str], bool]:
    """Run ``first`` in a transaction and hold it open, run ``second`` until
    it waits on a lock, then commit ``first``. Returns each one's outcome
    and whether ``second`` was seen waiting. A deadlock, or any other
    database error, is an outcome by its class name."""
    done = threading.Event()
    release = threading.Event()
    outcome: dict[str, str] = {}

    def run(name: str, act: Callable[[], object], *, hold: bool) -> None:
        try:
            with transaction.atomic():
                act()
                if hold:
                    done.set()
                    release.wait(timeout=15)
            outcome[name] = "done"
        except (MatchPermissionDenied, MatchActionDenied):
            outcome[name] = "refused"
        except Exception as error:
            outcome[name] = type(error).__name__
        finally:
            done.set()
            connection.close()

    holder = threading.Thread(target=run, args=("first", first), kwargs={"hold": True})
    waiter = threading.Thread(
        target=run, args=("second", second), kwargs={"hold": False}
    )
    holder.start()
    assert done.wait(timeout=10)
    waiter.start()
    waited = _waits_on_a_lock()
    release.set()
    holder.join(timeout=30)
    waiter.join(timeout=30)
    return outcome, waited


@pytest.mark.parametrize("remove", REMOVALS.values(), ids=REMOVALS)
def test_a_submission_that_waits_for_a_removal_is_refused(
    remove: Removal,
    application: PartnerApplication,
    grant: ClubApplicationGrant,
    admin: User,
    players: list[Player],
) -> None:
    outcome, waited = _race(
        lambda: remove(grant, admin),
        lambda: _send(application, players, grant.club),
    )

    assert waited
    assert outcome == {"first": "done", "second": "refused"}
    assert not Match.objects.exists()


@pytest.mark.parametrize("remove", [_by_the_club, _by_staff], ids=["club", "staff"])
def test_a_removal_waits_for_a_submission_that_came_first(
    remove: Removal,
    application: PartnerApplication,
    grant: ClubApplicationGrant,
    admin: User,
    players: list[Player],
) -> None:
    outcome, waited = _race(
        lambda: _send(application, players, grant.club),
        lambda: remove(grant, admin),
    )

    assert waited
    assert outcome == {"first": "done", "second": "done"}
    assert Match.objects.get().club_id == grant.club_id
    assert not ClubApplicationGrant.objects.exists()


def test_deleting_the_application_waits_for_a_submission_and_is_refused(
    application: PartnerApplication,
    grant: ClubApplicationGrant,
    admin: User,
    players: list[Player],
) -> None:
    """The match it then finds protects the application."""
    outcome, waited = _race(
        lambda: _send(application, players, grant.club),
        lambda: _with_the_application(grant, admin),
    )

    assert waited
    assert outcome == {"first": "done", "second": "ProtectedError"}
    assert Match.objects.count() == 1


def _correct(match: Match, application: PartnerApplication) -> None:
    players = [row.player for row in match.participants.order_by("pk")]
    edit_match(match, actor=application, **_content(players, games=OTHER_GAMES))


def _vouch(match: Match, application: PartnerApplication) -> None:
    vouch_for_match(match, actor=application)


@pytest.mark.parametrize("act", [_correct, _vouch])
@pytest.mark.parametrize("remove", [_by_the_club, _by_staff], ids=["club", "staff"])
def test_a_correction_or_vouch_that_waits_for_a_removal_is_refused(
    remove: Removal,
    act: Callable[[Match, PartnerApplication], None],
    application: PartnerApplication,
    grant: ClubApplicationGrant,
    admin: User,
    players: list[Player],
) -> None:
    report = record_match(
        submitted_by_user=players[0].account, **_content(players, games=((11, 3),) * 2)
    ).match
    confirm_match(report, actor=players[0].account)
    confirm_match(report, actor=players[2].account)
    match = _send(application, players, grant.club)

    outcome, waited = _race(
        lambda: remove(grant, admin), lambda: act(match, application)
    )

    assert waited
    assert outcome == {"first": "done", "second": "refused"}
    assert Match.objects.count() == 2
    assert Match.objects.get(pk=match.pk).status == MatchStatus.CONFIRMED
    assert not MatchVouch.objects.exists()


@pytest.mark.parametrize("act", [_correct, _vouch])
@pytest.mark.parametrize("remove", [_by_the_club, _by_staff], ids=["club", "staff"])
def test_a_removal_waits_for_a_correction_or_vouch_that_came_first(
    remove: Removal,
    act: Callable[[Match, PartnerApplication], None],
    application: PartnerApplication,
    grant: ClubApplicationGrant,
    admin: User,
    players: list[Player],
) -> None:
    report = record_match(
        submitted_by_user=players[0].account, **_content(players, games=((11, 3),) * 2)
    ).match
    confirm_match(report, actor=players[0].account)
    confirm_match(report, actor=players[2].account)
    match = _send(application, players, grant.club)

    outcome, waited = _race(
        lambda: act(match, application), lambda: remove(grant, admin)
    )

    assert waited
    assert outcome == {"first": "done", "second": "done"}
    assert not ClubApplicationGrant.objects.exists()
    if act is _vouch:
        assert MatchVouch.objects.get().match_id == match.pk
    else:
        assert Match.objects.get(corrects=match).club_id == grant.club_id


def test_a_void_does_not_wait_for_a_removal(
    application: PartnerApplication,
    grant: ClubApplicationGrant,
    admin: User,
    players: list[Player],
) -> None:
    match = _send(application, players, grant.club)

    with transaction.atomic():
        _by_the_club(grant, admin)
        outcome: list[str] = []

        def void() -> None:
            try:
                void_match(match, actor=application)
                outcome.append("done")
            finally:
                connection.close()

        runner = threading.Thread(target=void)
        runner.start()
        runner.join(timeout=10)
        assert outcome == ["done"]

    assert Match.objects.get().status == MatchStatus.VOIDED


@pytest.mark.parametrize("remove", [_by_the_club, _by_staff], ids=["club", "staff"])
def test_a_removal_waits_for_a_release_that_came_first(
    remove: Removal, players: list[Player], moderator: User
) -> None:
    in_trial = direct_application()
    grant = ClubApplicationGrantFactory.create(application=in_trial)
    admin: User = UserFactory.create(mfa=True)
    ClubRoleFactory.create(club=grant.club, account=admin)
    match = _send(in_trial, players, grant.club)

    def release() -> None:
        result = release_application_matches(
            in_trial, recorded_since=date(2020, 1, 1), actor=moderator, reason=REASON
        )
        assert result.released == 1

    outcome, waited = _race(release, lambda: remove(grant, admin))

    assert waited
    assert outcome == {"first": "done", "second": "done"}
    assert not ClubApplicationGrant.objects.exists()
    assert Match.objects.get(pk=match.pk).status == MatchStatus.CONFIRMED


def test_a_release_that_waits_for_a_removal_is_refused(
    players: list[Player], moderator: User
) -> None:
    in_trial = direct_application()
    grant = ClubApplicationGrantFactory.create(application=in_trial)
    admin: User = UserFactory.create(mfa=True)
    ClubRoleFactory.create(club=grant.club, account=admin)
    match = _send(in_trial, players, grant.club)
    results: list[int] = []

    def release() -> None:
        result = release_application_matches(
            in_trial, recorded_since=date(2020, 1, 1), actor=moderator, reason=REASON
        )
        results.append(result.refused)

    outcome, waited = _race(lambda: _by_the_club(grant, admin), release)

    assert waited
    assert outcome == {"first": "done", "second": "done"}
    assert results == [1]
    assert Match.objects.get(pk=match.pk).status == MatchStatus.PENDING
