"""A moderator never releases a match they, or their application, submitted.

Besides a match they played in and a match of an Organizer they are a
member of, a bulk release refuses a match the moderator's own Account
submitted (a former member), and one submitted by a Partner Application
the moderator owns or whose owning Organizer the moderator is a member
of (#371). Made-up data only.
"""

from datetime import date

import pytest

from apps.accounts.models import User
from apps.clubs.models import OrganizerMember
from apps.clubs.tests.factories import OrganizerMemberFactory, verified_organizer
from apps.events.tests.factories import EventFactory
from apps.matches.models import Match, MatchFormat, MatchStatus
from apps.matches.services import record_match
from apps.matches.tests.conftest import WORKFLOW_GAMES
from apps.matches.workflow import BulkReleaseResult, release_organizer_matches
from apps.partners.models import PartnerApplication
from apps.partners.tests.factories import (
    OrganizerApplicationGrantFactory,
    approved_application,
)
from apps.players.tests.factories import PlayerFactory

pytestmark = pytest.mark.django_db

REASON = "Made-up release reason."


def _record(event: object, **submitter: object) -> Match:
    players = [PlayerFactory.create() for _ in range(4)]
    return record_match(
        format=MatchFormat.DOUBLES,
        team_a=players[:2],
        team_b=players[2:],
        games=WORKFLOW_GAMES,
        played_on=date(2026, 3, 1),
        event=event,  # type: ignore[arg-type]
        **submitter,  # type: ignore[arg-type]
    ).match


def _release(organizer: object, moderator: User) -> BulkReleaseResult:
    return release_organizer_matches(
        organizer,  # type: ignore[arg-type]
        recorded_since=date(2026, 1, 1),
        actor=moderator,
        reason=REASON,
    )


def _pending(match: Match) -> bool:
    match.refresh_from_db()
    return match.status == MatchStatus.PENDING


def test_a_match_the_moderator_submitted_is_refused(moderator: User) -> None:
    organizer = verified_organizer(trial=True)
    event = EventFactory.create(organizer=organizer)
    OrganizerMemberFactory.create(organizer=organizer, account=moderator)
    match = _record(event, submitted_by_user=moderator)
    # No longer a member: the match is still the moderator's own.
    OrganizerMember.objects.filter(account=moderator).delete()
    assert _release(organizer, moderator) == BulkReleaseResult(0, 0, 1)
    assert _pending(match)


def test_a_match_from_the_moderators_own_application_is_refused(
    moderator: User,
) -> None:
    organizer = verified_organizer(trial=True)
    event = EventFactory.create(organizer=organizer)
    application: PartnerApplication = approved_application(
        organizer=organizer, user=moderator
    )
    match = _record(event, submitted_by_application=application)
    assert _release(organizer, moderator) == BulkReleaseResult(0, 0, 1)
    assert _pending(match)


def test_a_match_from_an_application_of_the_moderators_organizer_is_refused(
    moderator: User,
) -> None:
    organizer = verified_organizer(trial=True)
    event = EventFactory.create(organizer=organizer)
    platform_owner = verified_organizer()
    OrganizerMemberFactory.create(organizer=platform_owner, account=moderator)
    application = approved_application(organizer=platform_owner)
    OrganizerApplicationGrantFactory.create(
        organizer=organizer, application=application
    )
    match = _record(event, submitted_by_application=application)
    assert _release(organizer, moderator) == BulkReleaseResult(0, 0, 1)
    assert _pending(match)
