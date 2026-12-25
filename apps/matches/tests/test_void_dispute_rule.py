"""Which void is the Organizer's own, by its Audit Event's rule (#586).

``void_match(as_organizer=True)`` on a match with no open dispute stores
``organizer_void`` in its ``match.void`` event's ``after``. No other void
does, so a moderator's or a partner's void is never taken for one.
Made-up data only.
"""

import pytest

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.audit.models import AuditAction, AuditEvent
from apps.clubs.tests.factories import OrganizerMemberFactory
from apps.events.models import Event
from apps.matches.models import Match, MatchFormat, MatchType, SubmissionBatch
from apps.matches.services import record_match
from apps.matches.tests.conftest import WORKFLOW_GAMES, WORKFLOW_PLAYED_ON
from apps.matches.tests.factories import (
    direct_application,
    end_direct_trial_for_test,
)
from apps.matches.workflow import dispute_match, void_match, void_submission_batch
from apps.players.models import Player

pytestmark = pytest.mark.django_db

REASON = "Made-up reason for a test."


@pytest.fixture
def member(event: Event) -> User:
    account: User = UserFactory.create()
    OrganizerMemberFactory.create(organizer=event.organizer, account=account)
    return account


def _record(
    players: list[Player],
    event: Event,
    member: User,
    batch: SubmissionBatch | None = None,
) -> Match:
    return record_match(
        format=MatchFormat.DOUBLES,
        team_a=players[:2],
        team_b=players[2:],
        games=WORKFLOW_GAMES,
        played_on=WORKFLOW_PLAYED_ON,
        submitted_by_user=member,
        event=event,
        submission_batch=batch,
    ).match


def _after(match: Match, action: str) -> dict[str, object] | None:
    return AuditEvent.objects.get(action=action, target_object_id=str(match.pk)).after


def test_the_organizer_s_void_stores_its_rule(
    players: list[Player], event: Event, member: User
) -> None:
    match = _record(players, event, member)

    void_match(match, actor=member, reason=REASON, as_organizer=True)

    assert _after(match, AuditAction.MATCH_VOID) == {
        "status": "voided",
        "rule": "organizer_void",
    }


def test_a_void_that_settles_a_dispute_stores_no_rule(
    players: list[Player], event: Event, member: User
) -> None:
    match = _record(players, event, member)
    dispute_match(match, actor=players[0].account)

    void_match(match, actor=member, reason=REASON, as_organizer=True)

    assert _after(match, AuditAction.DISPUTE_OUTCOME) == {"status": "voided"}
    assert not AuditEvent.objects.filter(action=AuditAction.MATCH_VOID).exists()


def test_a_member_s_void_outside_the_operation_stores_no_rule(
    players: list[Player], event: Event, member: User
) -> None:
    match = _record(players, event, member)

    void_match(match, actor=member)

    assert _after(match, AuditAction.MATCH_VOID) == {"status": "voided"}


def test_a_bulk_void_stores_no_rule(
    players: list[Player], event: Event, member: User, moderator: User
) -> None:
    batch = SubmissionBatch.objects.create(submitted_by_user=member, event=event)
    match = _record(players, event, member, batch)

    void_submission_batch(batch, actor=moderator, reason=REASON)

    assert _after(match, AuditAction.MATCH_VOID) == {"status": "voided"}


def test_a_partner_void_stores_no_rule(players: list[Player]) -> None:
    application = direct_application()
    match = record_match(
        format=MatchFormat.DOUBLES,
        team_a=players[:2],
        team_b=players[2:],
        games=WORKFLOW_GAMES,
        played_on=WORKFLOW_PLAYED_ON,
        submitted_by_application=application,
        match_type=MatchType.TOURNAMENT,
    ).match
    end_direct_trial_for_test(application)

    void_match(match, actor=application)

    assert _after(match, AuditAction.MATCH_VOID) == {"status": "voided"}
