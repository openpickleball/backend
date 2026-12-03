"""Settling a dispute checks the Organizer's authority again under the
locks (#33 review). Made-up data only.

``resolve_dispute`` checked ``settles_dispute`` only before its
transaction. A membership or grant removal, or an unverify, that commits
between that check and the row lock still voided or confirmed the match
and wrote ``dispute.outcome``. ``void_match`` sends a disputed match
through it, so the partner DELETE had the same gap. Each test makes the
change while the service takes its locks (inside ``_lock``), as a
concurrent transaction committing just before the lock would.
"""

from collections.abc import Callable
from datetime import date

import pytest

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditEvent
from apps.clubs.models import OrganizerMember
from apps.clubs.services import unverify_organizer
from apps.clubs.tests.factories import OrganizerMemberFactory, verified_organizer
from apps.events.models import Event
from apps.events.tests.factories import EventFactory
from apps.matches import workflow
from apps.matches.models import Match, MatchFormat, MatchStatus
from apps.matches.permissions import MatchActionDenied
from apps.matches.services import record_match
from apps.matches.workflow import dispute_match, resolve_dispute, void_match
from apps.partners.models import OrganizerApplicationGrant, PartnerApplication
from apps.partners.tests.factories import (
    OrganizerApplicationGrantFactory,
    approved_application,
)
from apps.players.models import Player
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

PLAYED_ON = date(2026, 6, 1)
REASON = "Made-up reason for a test."


@pytest.fixture
def event() -> Event:
    made: Event = EventFactory.create(organizer=verified_organizer())
    return made


@pytest.fixture
def players() -> list[Player]:
    return [PlayerFactory.create() for _ in range(2)]


def _disputed(
    event: Event,
    players: list[Player],
    *,
    application: PartnerApplication | None = None,
    submitter: User | None = None,
) -> Match:
    match = record_match(
        format=MatchFormat.SINGLES,
        team_a=players[:1],
        team_b=players[1:],
        games=((11, 7),),
        played_on=PLAYED_ON,
        submitted_by_application=application,
        submitted_by_user=submitter,
        event=event,
    ).match
    return dispute_match(match, actor=players[0].account)


def _member(event: Event) -> User:
    account: User = UserFactory.create()
    OrganizerMemberFactory.create(organizer=event.organizer, account=account)
    return account


def _during_lock(monkeypatch: pytest.MonkeyPatch, change: Callable[[], None]) -> None:
    """Run ``change`` as the service takes the match's locks."""
    original = workflow._lock

    def locking(match: Match) -> Match:
        change()
        return original(match)

    monkeypatch.setattr(workflow, "_lock", locking)


def _unverify(event: Event) -> Callable[[], None]:
    def change() -> None:
        verifier = event.organizer.verified_by
        assert verifier is not None
        unverify_organizer(event.organizer, actor=verifier)

    return change


def _remove_member(member: User) -> Callable[[], None]:
    def change() -> None:
        OrganizerMember.objects.filter(account=member).delete()

    return change


def _remove_grant(application: PartnerApplication) -> Callable[[], None]:
    def change() -> None:
        OrganizerApplicationGrant.objects.filter(application=application).delete()

    return change


def _unchanged(match: Match, events: int) -> None:
    assert Match.objects.get(pk=match.pk).status == MatchStatus.DISPUTED
    assert AuditEvent.objects.count() == events


def test_a_member_removed_before_the_lock_does_not_resolve(
    event: Event, players: list[Player], monkeypatch: pytest.MonkeyPatch
) -> None:
    match = _disputed(event, players, submitter=_member(event))
    member = _member(event)
    events = AuditEvent.objects.count()
    _during_lock(monkeypatch, _remove_member(member))

    with pytest.raises(MatchActionDenied):
        resolve_dispute(match, actor=member, outcome=MatchStatus.VOIDED, reason=REASON)

    _unchanged(match, events)


def test_an_organizer_unverified_before_the_lock_does_not_resolve(
    event: Event, players: list[Player], monkeypatch: pytest.MonkeyPatch
) -> None:
    match = _disputed(event, players, submitter=_member(event))
    member = _member(event)
    events = AuditEvent.objects.count()
    _during_lock(monkeypatch, _unverify(event))

    with pytest.raises(MatchActionDenied):
        resolve_dispute(
            match, actor=member, outcome=MatchStatus.CONFIRMED, reason=REASON
        )

    _unchanged(match, events)


def _granted(event: Event) -> PartnerApplication:
    application = approved_application()
    OrganizerApplicationGrantFactory.create(
        organizer=event.organizer, application=application
    )
    return application


def test_a_grant_removed_before_the_lock_does_not_void_a_disputed_match(
    event: Event, players: list[Player], monkeypatch: pytest.MonkeyPatch
) -> None:
    application = _granted(event)
    match = _disputed(event, players, application=application)
    events = AuditEvent.objects.count()
    _during_lock(monkeypatch, _remove_grant(application))

    with pytest.raises(MatchActionDenied):
        void_match(match, actor=application, reason=REASON)

    _unchanged(match, events)


def test_an_organizer_unverified_before_the_lock_does_not_void_a_disputed_match(
    event: Event, players: list[Player], monkeypatch: pytest.MonkeyPatch
) -> None:
    application = _granted(event)
    match = _disputed(event, players, application=application)
    events = AuditEvent.objects.count()
    _during_lock(monkeypatch, _unverify(event))

    with pytest.raises(MatchActionDenied):
        void_match(match, actor=application, reason=REASON)

    _unchanged(match, events)
